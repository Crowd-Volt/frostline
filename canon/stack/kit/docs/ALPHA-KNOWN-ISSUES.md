# Frostline alpha: known issues

For the private alpha, release 4.37.9.1 (4.37.9 with newer tools and no runtime change, listed under "New in 4.37.9.1"; 4.37.9 is 4.37.8.4 plus what is listed under "New in 4.37.9": a full release on the 4.37.8 core; 4.37.8.4 is 4.37.8.3 with newer tools and no runtime change, listed under "New in 4.37.8.4"; 4.37.8.3 is 4.37.8.2 with newer tools and no runtime change, listed under "New in 4.37.8.3"; 4.37.8.2 is 4.37.8.1 with newer tools and no runtime change, listed under "New in 4.37.8.2"; 4.37.8.1 is 4.37.8 with newer tools and no runtime change, listed under "New in 4.37.8.1"; 4.37.8 is 4.37.7.2 plus what is listed under "New in 4.37.8"; 4.37.7.2 is 4.37.7.1 with newer tools and no runtime change: lean MCP results, the watch viewer and its control lease; 4.37.7.1 is 4.37.7 plus what is listed under "New in 4.37.7.1"; 4.37.7 is 4.37.6 plus what is listed under "New in 4.37.7"; 4.37.6 is 4.37.5 plus what is listed under "New in 4.37.6"; 4.37.5 is 4.37.4 plus what is listed under "New in 4.37.5"; 4.37.4 is 4.37.3 plus what is listed under "New in 4.37.4"; 4.37.3 is 4.37.2 plus what is listed under "New in 4.37.3"; 4.37.2 is 4.37.1 plus what is listed under "New in 4.37.2"; 4.37.1 is 4.37 plus what is listed under "New in 4.37.1"; 4.37 is 4.36.1 plus what is listed under "New in 4.37"; 4.36 is 4.35.3 plus the team-box, flow, recording, view and runtime work listed under "New in
4.36"; the timings are 4.35's unless marked with a later release). Every number was measured on the release it names. "Fresh machine" means a new 4-CPU,
16 GB Azure Arm VM (Standard_D4ps_v6, Ubuntu 24.04, standard SSD) set up exactly as the quickstart says.

## New in 0.1: a window floated over the app covers what is under it (W2-input r1)

- A window in front of the app's own that takes a touch (Expo's dev-tools gear, a debug overlay, a chat bubble) now covers
  what is under it. `ui-tree --hit` marks such a node `hit: false` with `hit_by` (the overlay's node, or `hit_by_cls`) and
  `hit_win` (its window's class); the default `look` leaves it out; `tap-label` names the overlay in `covered_by` and
  `occluded_tap`, refuses it with `--strict-hit`, and its `effect.covered` is true. Before, the hit test ran only in the
  node's own window: a tap under the gear reported `covered: false, navigated: true` while the gear took it.
- The `effect` of `tap` reads the tree with the hit test now: `covered`, `target_hittable`, and a new `covered_by` (what takes
  the touch) and `note` say that the point you tapped was under a sheet or a floating window, whether or not the screen changed.
  The test is made at a node's centre, so a point beside the covering view, in the same node, reaches it and is not covered.
- Not covering: the keyboard's windows (the keyboard rule owns them), hidden or transparent windows, windows that take no
  touches, and pass-through windows where they answer nothing. Frostline's status bar band (a tap in it scrolls to top, as on a
  device) covers what is under it. A tap's tree reads skip the hit pass over every visible node (about 0.26 ms a node); the hit test is asked only about the nodes under the point the tap aims at, and a covering status bar is named "the status bar" in `covered_by` and `occluded_tap`.

## New in 0.1: the input verbs settle in the background (W2-input r1, r2)

- `tap`, `tap-label`, `type`, `swipe` and `key` now return as soon as the input is delivered, with `settled: false` and a
  `settle_note`, and no `effect`. The core keeps watching the screen settle while it holds the device's turn. The next call on
  that device that reads or acts on the screen waits for the settle first (the same limit `--settle-timeout` set, 5 app
  seconds by default). Every device verb waits, Go or Python (`look`, `ocr`, `motion`, `frame`, `stats`, `appearance`,
  `posture`, `snapshot`, `data`, `push-file`, `flow`, `record`, another input, ...), except the ones that never read or change the
  screen: `ps`, `status`, `devices`, `apps`, `logs`, `version`, `help`, `doctor`, `net`, `trust`, `forward`, the app and trust
  stores, and the core's own steps. The verb's manifest says which (`guard.screen`); one that does not say waits. The core's
  server holds the wait for the verbs it admits; the Python CLI serves the others directly, and for them the watch holds a lock
  on a file in the device's folder (the solo session's folder for a call that names no device; `settling.*`) that they wait on,
  up to the watch's own end plus two seconds. `down`, `up` and `relaunch` end the watch; `snapshot restore` and `data clear` wait
  for it.
- The Go verbs that print one reply object (`tap`, `tap-label`, `swipe`, `key`, `back`, `type`, `multitouch`, `look`, `ui-tree`,
  `screenshot`, `find`, `expect`, `wait-for`, `wait-stable`) carry the input's effect as `previous_input` (`cmd`, `id`,
  `settled`, `settle_ms`, `effect`: `screen_changed`, `tree_changed`, `navigated`, `target_hittable`, `covered`). In a terminal it
  is one line before the output (`  ↳ previous tap: navigated; settled in 740 ms`). It is carried once, only to the caller that
  sent the input: the same uid and, for a call the service account makes for a member (`sudo -u frostline frostline ...`, Code
  Mode, MCP), the same member. A Python verb waits but does not carry it; the next Go reply does.
- A call that runs out of its own time while it waits says so (`the call ran out of time waiting for the previous input's
  screen to settle; nothing was sent`) and sends nothing.
- A tail ends the caller's call slot with the reply, so a script that drives several devices is not counted against its
  `MaxPerUID` calls while the watches run. It still holds that device's turn, and one of the caller's six places in its queue.
- `type` writes the run's record of the typed text (what a following `wait-for` reads) from the settled screen, not the one at delivery.
- Why: an agent spends seconds between calls, so the settle (about 0.7 to 4 s) overlaps with that time. Nobody reads or taps
  a moving screen, because the next call waits. Code Mode's own `d.tap({x, y})` and `d.tap(ref)` take the same way as any other
  tap; there is no separate fast route into the device for them any more.
- The wait stays in the call when the call asks to see the result: `--settle` (Code Mode `settle: true`), `--expect-*`,
  `--strict`, and `back`, which judges the screen it lands on and never leaves its settle to a later call. `--no-wait`
  still means "never watch": no `effect`, no `previous_input`, and the next call does not wait, so a read right after it can
  show a moving screen. `multitouch` never waited and still does not. A call whose service cannot follow it up settles in
  the call, as before.
- A script that read `effect` or `settled` from a tap, swipe, key or type reply must pass `settle: true` (`--settle`), or
  read `previous_input` in the next reply. A tap that no later call reads never says whether it did anything.

## New in 0.1: `swipe`, `key`, `back`, `type`, `tap-label` and `multitouch` are answered by the Go core

- Replies keep their fields (`ok`, `from`/`to`/`duration_ms`/`ease`/`kick` or `key`/`count`/`held`, `plan`,
  `injector`, `effect`, `settled`, `settle_ms`, `time`). `--no-wait`, `--settle-timeout`, `--strict`, `--between`,
  `--hold`, `--after`, `--curve`, `--ease`, `--no-kick`, `--count`, `--gap`, `--down`, `--up` and `--timeline` work as before,
  and so do `--expect-*` and `--step` (in Code Mode, `expect` on `d.key` and on a drag gesture). The expectation is checked
  after the input; the input is sent once whatever the check says.
- The wait of a `swipe` or `key` with `--expect-*` is app time: on a `--time-scale N` device the call is given N times as
  long (at most an hour more than the command's own limit).
- `swipe` and `key` no longer take `--only`, `--verify-settle`, `--surprise-key`, `--surprise-config` or `--keep-target`,
  and `--help` no longer lists them. Such a call is refused (exit 2) before anything is sent, and `next` names what to run
  instead: `frostline look --only buttons`, `frostline wait-stable` or `frostline look`.
- A device whose supervisor was started before this change refuses `swipe` and `key` with nothing sent, and says to stop
  it and start it again (`frostline down`, then `frostline up APP`). `frostline relaunch` is not enough: it keeps the
  supervisor. Updating from 4.38.x already needs every device down first, so this only concerns updates between newer builds.
- A plan is sent at most once per request. When its outcome cannot be established the call fails with
  `outcome-unknown` instead of sending it again.
- All three need the device's control socket (on by default).
- **`back`** keeps its reply fields (`ok`, `how`, `changed_by`, `navigated`, `changed_share`, `navigation_inputs`,
  `back_s`, `plan`, `tap`/`label`/`cls` or `swipe`/`orientation`, `settled_s`, `effect`, `settled`, `settle_ms`) and its
  errors (`not-navigated`, exit 15; `timeout`, exit 5). It refuses the same options as `swipe` and `key`, treats a device
  whose supervisor is old the same way, and takes `--expect-*` as they do. What differs:
  - `changed_share` is the share of the screen's tiles below the status bar that look different (it was the area of the
    display's last repaint);
  - `--timeout` and the 3 s before the status-bar tap are app time: on a `--time-scale N` device they are N times as long;
  - the status-bar tap that finishes a pending pop is an input of its own, journaled under the call's id plus `.nudge`;
  - while a frame-step take or `frame freeze` holds the device clock, `back` is refused with nothing sent.
- A flow's `back` step still runs the Python code, until flows move to the Go core.
- **`type`** keeps its reply fields on every path (`text`, `via`, `plan`/`injector` or the insert's status or `pacing`, `ok`,
  `check`, `compare`, `settle_s`, `field`, `responder`, `field_secure`, `into`, `replaced`, `submit`, `effect`, `settled`,
  `settle_ms`, `time`) and its failures (`verify`, exit 10; `no-effect`, exit 18). The typed-field check never deletes
  text it cannot prove this call typed (a caret inside the text, a replaced selection and a secure field that already
  held text are left as they are). Text typed over a selection is not typed again, also when it starts with the selected
  text; where the app cannot say whether there was a selection (a web field), such a reading answers `unverified`. It takes `--expect-*` as `swipe` and
  `key` do and refuses the same options. What differs:
  - a ref (`type REF TEXT`, `--into REF`) no longer returns screen rows with the reply: run `frostline look`;
  - `--into LABEL` picks the field `tap-label` picked before: of several text fields with the label, the last one a
    touch reaches. `--index N` counts the matching text fields from 0, and the reply's `into.tap` says only `ok`. The
    field that has focus is left untapped only when its text is the target's and no other field on the screen holds it;
    otherwise the target is tapped (also an empty one). A field under the keyboard is scrolled up first, as before;
  - when the device does not say that typed keys finished, nothing is sent again: the field is read, and unless it shows
    the whole text the call fails with `unverified: outcome unknown` (look at the field before typing again);
  - every input of one call is journaled (the first under the call's own id), so a repeated request types nothing and
    says `unverified`; the journal keeps only a salted digest of a secret's keys;
  - the files a read of the field leaves in the device's folder are removed once read for every `type`, not only for
    secrets;
  - while a frame-step take or `frame freeze` holds the device clock, `type` is refused with nothing sent;
  - the old check's debugging switches (its forced one-key pace, old timing, hash, trace, focus wait, retype pace and
    key hold time) no longer change `type`.
- **`tap-label`** keeps its reply fields (`label`, `cls`, `tap`, `frame`, `candidates`, `plan`, `injector`, `settle`, and when they
  apply `target_animating`, `occlusion`, `scrolled`/`scroll`, `covered_by`, `skipped_unhittable`, `selected_hittable`,
  `hit_moved`, `occluded_receiver`/`occluded_tap`, `drawn`, then `effect`, `settled`, `settle_ms`, `time`), its options
  (`--contains`, `--index`, `--unique`, `--wait`, `--hold`, `--no-settle`, `--drawn`, `--scroll`, `--scroll-dir`,
  `--allow-occluded`, `--strict-hit`, `--expect-*`) and its failures (`not-found`, `ambiguous`, `occluded`, `not-drawn`,
  `selection-changed`). It searches as `find` does. What differs:
  - `--only`, `--verify-settle`, `--surprise-key`, `--surprise-config` and `--keep-target` are refused with nothing sent; run
    `frostline look` after the tap for the rows;
  - a label under the status bar is moved below it only where the device profile says how tall the bar is and the screen
    shows a status-bar view; the check that looked for the status-bar window is gone;
  - the global `--verbose` no longer adds a hosted view service's process name to the reply;
  - the scrolls that take a label out from under the keyboard, and `--scroll`'s pages, are inputs of their own, journaled
    under ids derived from the call's;
  - while a frame-step take or `frame freeze` holds the device clock, `tap-label` is refused with nothing sent, as before.
- **`multitouch FILE`** keeps its reply (`fingers`, `duration_ms`, `frames`, `plan`, `injector`, `semantics`, `frame_ms_used`)
  and its two semantics. The file is read by the core as a regular file of at most 16 MiB and is checked before anything is
  planned (1 to 5 fingers, 2 to 4,096 samples each, at most 600 s); `multitouch -` (stdin) is gone.
- **`tap --hold`** over 10 s (a long press) is one finger held for the whole time, sent as a plan, by the Go core. It takes
  `X Y`, `REF` and `--text`, `--expect-*`, `--no-wait` and `--settle-timeout`; `--count`, `--gap`, `--wait` and `--ocr-only` do
  not go with it.
- A flow's `inputText` and `eraseText` still run the Python code, until flows move to the Go core. The two rules above
  about selections and unfinished keys hold for them too, for a field typed in one run of keys.
- A device takes 65,536 inputs in one app launch. Typing into a React Native field, and typing a secret or into a
  web-page field with two or more devices up, uses one for every key: about 6 hours of continuous typing fills it. Every
  later tap, type, swipe and key is then refused with `relaunch the device: its input log is full; nothing was sent`.
  Run `frostline relaunch`.

## New in 0.1: a device nobody has started answers `no-session`, exit 3 (W2-codemode r4)

- A call that needs a running app on a device nobody has started, and that you may start, now answers `no-session` with exit 3
  (`"error": "no-session"` in `--json`, `code: no-session` in Code Mode). It answered `permission` with exit 2 before ("has no
  app running yet"). This holds in the CLI, the Go core and Code Mode, for `look`, `status`, `logs` and the other calls
  that read or act on the screen. A script or check that tested `exit 2` or `"error": "permission"` after a first call on a
  fresh device should test for `no-session` (exit 3), and run `frostline up APP` first.
- Unchanged: another member's device is still `permission` with exit 2 (`Device X is private to its owner`; in Code Mode a run
  reaches only a device its member owns), and so is `status --solo`.
- `up` of an app that is not added names the app and the ones that are (`no app called 'NAME' is added. Added: A, B`), and
  `next` is the `frostline add` to run. On a shared box a member's own apps are listed as `OWNER/NAME`.
- In Code Mode a refused call the script did not catch is `usage` (with the shape the call accepts), not `other`; a script's own
  `TypeError` is still `script-error`.

## Remote device workflows

Build in your checkout or on a build service, select your remote context, then use `frostline add PATH` and
`frostline up APP` on your machine. Start any backend or Metro process on the same machine as the client. Authorize
the target with the local client’s `forward allow localhost:8081`, then run `frostline forward 8081`. Use a named forward if
the app expects a hostname. Use the client’s `forward status` to inspect tunnel health.

B11 retires `svc`, `job`, box-side source staging, and backend injection. Start and stop your own processes where
the client runs. Use the local client for trusted build hooks, and upload a built app for each side of a comparison. Older release notes below describe the commands available
in those releases.

## Known limits (0.1 preview)

A laptop's own `frostline` (a context made by the install line `sudo frostline team add NAME` prints, or by
`frostline login INVITE`; it needs a team box) drives devices, uploads apps, forwards ports and runs MCP for your own devices.
These parts failed through a context in earlier kits; each works in this release, and an older box still needs the working
alternative:

| From a laptop's own frostline | In this release | On an older box |
|---|---|---|
| `version`, `ps`, `help` | work: `version` shows the laptop's front and the box's build, `ps` lists your own devices, `help` lists the verbs a laptop runs. Other commands and help topics (`help media`) are box-only and say why. | `ssh you@BOX frostline version` (or `ps`, `help`) |
| MCP `execute` and `search` | work with the invite's token (the `drive` scope) for your own devices, and with a token pinned to one device for that device only. The session runs in your own MCP broker unit (`frostline-mcp@NAME`), which `team add` and every install set up. Code Mode (`run`) is on by default, so `execute` works as soon as the token is in place; an admin can turn it off with `--no-code-mode` at install or `echo off \| sudo tee /etc/frostline/run`. | MCP over ssh: `claude mcp add frostline -- ssh you@BOX frostline mcp` |
| `screenshot` | works (the device's control socket is published by default) | `ssh you@BOX frostline screenshot - > home.png` |
| `frostline forward --device lap1` (a device alias) | the box's forward helper maps your alias to your own device and never to another member's | refused until the box's kit is updated |
| `frostline update` | works in this release: it replaces the laptop's front with the box's pinned build (checked against the box's signed manifest) and, on a machine that also has the kit, follows the context you name (`--context NAME`) or the saved current one. With several contexts and none current it asks for `--context NAME`. Earlier kits refused ("does not run through a context yet"): run the install line from a fresh `team invite NAME` again. |

How a laptop gets in, in order: the admin runs `sudo frostline team add NAME` on the box; it switches on NAME's own serve
and prints the install line for the laptop (and the invite it carries). The laptop runs that line; it installs the front
and logs in, so there is no separate login step. A box installed without `--team` has no team: run the
installer again with `--team` (your apps and devices are kept), then `sudo frostline team add YOU` with your own account
name serves your own laptop. The invite's token covers `drive`, `install` and `forward`, and `drive` is what MCP needs: an agent on your laptop acts on your own devices. For an agent that should touch one device only, make a pinned token on the box as NAME (`frostline token create --name N --scope drive --device D`) and log in with it under its own `--name` (`frostline login URL --pin PIN --core-key FP --name N --token-file FILE`: URL and PIN are the `url` and `pin` of `frostline context ls --json`, FP the 64 hex digits after the pin in the invite `flinv3:HOST:PORT:PIN:FP:...`); its MCP session reaches that device and no other. The `admin` scope is for admin verbs only.

A serve is switched on only by `team add` and `team invite`. Installs and upgrades restart the serves that are on and never
turn one on or off. `sudo systemctl disable --now frostline-serve@NAME` switches one off and keeps the person in the team.

After an upgrade from a kit that had the Python serve (`frostline_serve.py`, started by hand): the installer stops a Python
serve that is still running, by its exact process id, and logs the account it ran as; `frostline doctor --host` warns about
one that is left. Its tokens in `~/.config/frostline-serve/` are dead and that folder can be deleted. The Go serve keeps its
own tokens in `~/.config/frostline/serve` (`frostline token ls`).

## Removed commands (after 4.38)

Each old spelling answers with `removed` and the line below. Older release notes keep their history without the commands.

| Removed | Use instead |
|---|---|
| double tap | `frostline tap 201 437 --count 2` (`--gap MS`, `--hold MS`) |
| press and hold | `frostline tap 105 165 --hold 20000` |
| drag after a hold | `frostline swipe 105 165 186 110 500 --hold 300ms` (`--after 15s` keeps the finger down at the end) |
| wait for the first screen | `frostline wait --for first-ui` |
| inline step lists | `frostline run check.ts` or `frostline flow FILE.yaml` |
| locator queries, also on `tap` and `type` | `frostline look --only buttons`, then `frostline tap @e2~s1` |
| agent sessions and their default device | `--device NAME` on each call, or `export FROSTLINE_DEVICE=NAME`; `frostline mcp` still gives each connection its own device |
| recording a contact sheet afterwards | `frostline record /tmp/take --seconds 5 --strip` |
| one-command clip of a flow | `frostline record /tmp/take --seconds 5 --video` while the app is driven |
| app crawl and crawl diff | a script: `frostline run check.ts` with `d.look` and `d.tap` |
| frostline client (the laptop client's install command and installer script) | on the box `sudo frostline team add NAME` (a team box); on the laptop the install line it prints, which installs the front and logs in (`frostline login INVITE`) |

`wait-for --verbose` no longer adds the view service's name (`process`) to the node it matched on a hosted sheet: the front does not
send `--verbose` to the core. `frostline ui-tree` lists `process` on every hosted node.

Without an agent session a shell has no automatic teardown when it goes away: pass `--minutes N` to `up`, and run
`frostline down` when you finish.

## WebGL in web views

`WKWebView` content cannot use WebGL: `canvas.getContext('webgl')` and `'webgl2'` return `null` ("Could not create a WebGL
context."), so three.js scenes, model viewers and other WebGL pages inside an app (including React Native WebViews) stay
blank. The rest of the page draws, and WebAssembly, Workers and AVIF/WebP images work (measured on 4.37.17). Native
Metal, SceneKit and SpriteKit drawing are not affected.

## Idle runner memory

The installed runner can park in the Go worker on an ordinary DeviceHost app session. Add `device` to `--variant`,
for example `--variant device`, and leave relaunch enabled. The handoff waits for the guest policy check,
four task snapshots and active background checks to finish. Launch secrets and XCTest
keep the Python runner. The launch worker log records why the runner stayed in Python.

## Timings you can expect

- **Install:** about 11 minutes (646 s, the median of three fresh installs of 4.37.8 on a 4-CPU cloud machine; 4.37.7.2 on the same machine, alternating: 675 s. Our goal is 600 s and it is not met). Most of it is downloading and unpacking Apple's simulator runtime and checking it; a slower
  download or disk makes it longer. The shader compiler (clang-19, llvm-19), ffmpeg and a C compiler (build-essential)
  install after that, in the background, for a minute or two; `frostline selftest` warns until they are in.
- **First app after install:** about 14 s (13.6 s for an app that does not wait on the internet, 13.9 s for one that does; 11.4-15.7 s across
  eight fresh-machine runs during this release). The shared cache builds in the background for about 10-15 minutes after
  install; launches meanwhile take 12-16 s.
- **Later launches:** 10-12.5 s cold (after the page cache is dropped); 7-10 s warm.
- **UI tests (XCUITest):** the first test of a session about 2 minutes, each later run about 35 s.

## Device profiles

`frostline up --profile lean` (`--profile warm` is the default; `FROSTLINE_DEVICE_PROFILE=lean` does the same when the flag is absent) chooses how much a device starts early.
`frostline status` names the profile of a session (`profile`; human output says "lean profile").

- **`warm` (the default).** After an app's first screen the device starts the keyboard service in the background, so the
  first keyboard answers at once.
- **`lean`.** The keyboard service starts on its first use too: the first keyboard of a text field takes 1.7 s against 1.45 s
  (Wikipedia, medians of three runs with the shared cache). An app that never shows a keyboard pays nothing.
- **The document picker's extension and the share services start on first use in both profiles.** The first use costs more,
  once per app launch (with the shared cache, medians of three runs): the document picker 4.8 s against 3.5 s started early,
  a share sheet shown 4.4 s after launch 3.8 s against 2.4 s. A share sheet or picker shown in the app's first seconds can
  exceed a tight timeout while its service starts. Starting them early cost every launch about 5 CPU-s, used or not
  (measured on an 8-CPU host, 2026-11-26), and about 70 MiB of memory per idle device together with the keyboard.
  Location services stay warm in both profiles (a cold location service can fail a call made during launch).
- **Start one early:** the variant tokens `pwpicker` and `pwsharingd` (in either profile) and `pwkbd` (in lean) start that
  service after the first screen (for example `--variant pwpicker+pwsharingd` for a test with a first-use time budget);
  `FROSTLINE_PREWARM_KBD=0|1` sets the keyboard's default in either profile.
- **Choose lean** for many idle devices, flows that type rarely, or CI suites whose timing budgets are generous. Keep `warm` for an
  agent that drives one device interactively and for text-entry apps.
- **`frostline test`** takes the profile as a variant: `--variant lean`. The MCP `up` tool takes `lean` in its `variant` field,
  or the server's environment can set `FROSTLINE_DEVICE_PROFILE`.

## Updates

- **`frostline update` from 4.34 to 4.35** changes the runtime core, so the first time takes about 2.5 minutes (155 s measured): it launches
  Settings once to build the new runtime view and LaunchServices' store. Your first app is then ready in about
  18 s, and later apps start in 12-16 s while the shared cache rebuilds in the background (about 12 minutes).
- **`frostline update` to 4.37.9** changes the runtime view (web content gets its accessibility roles, see "New in
  4.37.9"), so the shared cache is built again, once. What that one change costs, measured on an 8-CPU machine with a
  test kit that differed from 4.37.8.4 by it alone: the update took 300 s (22 s for an update that keeps the cache); the
  first app after it started in 18.9 s without the cache (12.3 s before the update); the new cache was built in the
  background in about 652 s; an app then started in 13.4 s (13.0 s before).
  The release kit, from 4.37.8.4 on our other 8-CPU machine: the update 157 s, the first app after it 18.4 s, the new
  cache in 175 s later, the same app then 16.4 s (16.2 s before the update). On a 4-CPU machine, with an app started
  every 30 s the whole time: the first start after the update took 116 s (it builds the new view), the next twenty 16
  to 25 s each, and the first start with the new cache came 757 s after the update (12.4 s). `frostline wait --for
  cache-ready` returns when the cache is in. Going back (`--rollback`) and forward again took 2 s each: both kits keep
  their own cache.
- **`frostline update` to 4.37.10** changes the provider and display sources, so the shared cache is built again, once,
  as with 4.37.9 above (`frostline wait --for cache-ready` returns when it is in). Going back (`--rollback`) and forward
  again takes seconds: both kits keep their own cache.
- **Updating to a kit this machine has set up before** (for example after a rollback) takes about 20 s, and apps start at
  their normal speed.
- **`--rollback`** takes 16-25 s (24 s from 4.36 back to 4.35.3 on our 8-CPU shared box); the previous kit's apps start from
  its cache (about 10 s). Updating again to a kit the machine has already set up takes about as long.
- An update to the kit you already run says so and changes nothing. A kit older than the alpha (4.33 and before) is
  refused as an update target.
- **The state folder's parents must be root's (4.36).** Install and update refuse a `--state` path whose folders above it
  are not all owned by root and writable only by root, or that goes through a symlink (pass the resolved path). The default
  `/var/lib/frostline` passes. An install under such a path (for example inside a home folder) must move first: the root
  helpers open the state by name, so whoever can write a parent could swap it under them.

## Code Mode, next release

- **A failed call throws a `FrostlineError`; a call that returns has `ok: true`.** `d.*` namespace calls (`d.frame.freeze`, `d.device.openUrl`) used to return `ok: false` and the scope refusals of `d.*` and `fl.*` were returned too; they all throw now (`code`, `message`, `reply`). Not found, an unmet expectation, busy, no effect, a refusal and a verb's own timeout are catchable and the run goes on. A lost reply, a broken tool or device, a teardown that left resources, the call limit and the run deadline end the run, and every later call throws `run-stopped` naming the call that did. A script that dies of an error it did not catch fails the run with that call's code and screen evidence, as before.
- **`Date.now()` and `new Date()` follow the run.** The worker's own clock reads a fixed instant (MEASURED: `new Date()` is 2022-01-01 plus 1 ms for the whole run); the clock now follows the run: it advances by itself (a loop that waits on `Date.now()` without calling the device finishes), and each device reply re-anchors it. Replies carry `run_elapsed_ms` (never decreasing) and `call_ms`, in app time like every duration: a `--time-scale 8` device reads one eighth of the host's time.
- **`d.watch` runs from a plain `frostline run`** (no image channel) and returns its measurements with `image_reason: "no-image-channel"`; `frames` above 12 is clamped and reported as `frames_requested`. `d.look({image: true})` says the same instead of returning nothing.
- **`fl.tap_and_diff` waits for the screen to settle** (`settle_ms`, 0 or 50 to 3000 app ms, default 300; at most 3 app seconds) before it diffs. `fl.assert_clean` lists why it was inconclusive (`incomplete`) and checks `timeout` app seconds (default 20) before each log read.
- **Messages.** `d.expect` names the unmet condition and the labels on screen; `d.device.openUrl` with an unregistered scheme says so and lists the registered ones (`scheme-not-registered`).
- Frame stepping is off by default. A box admin turns it on for every launch by writing `auto` to `/etc/frostline/frame-step` (owned by root, writable by root only); one launch can also ask for it with `--variant framestep`, or refuse it with `--variant noframestep`. With it on, `d.frame.freeze`, `d.frame.step` and `take --frame-step` work on a running `frostline up` device without a relaunch. A device without it answers `unsupported`; the error says why and `next` says what to do. With it on, a device uses a little more CPU while idle (about 0.02 core) and keeps its larger launch process instead of parking it.
- Still open: `d.watch` finds no moves for a sheet that slides in.

## New in 4.37.12

- **Pasteboard and Contacts.** The simulator starts the pasteboard and permission services for apps that need them.
- **Accessibility.** `frostline ui-tree` preserves long accessibility labels.
- **The live viewer is removed.** Frostline is for agents. The browser viewer (MJPEG and H.264 streams, touch input, visitor
  links), the `view` and `control` commands, the `view-url` code-mode call, the `--view` option of the serve endpoint with its
  `/v1/view` proxy, and the device streams `stream.avcc` and `stream.mjpeg` and the WebSocket `input` route are gone.
  Agents read the screen with `look`, `screenshot` and `record`; the serve endpoint still answers
  `GET /v1/devices/DEV/screenshot.png`. Input from several CLI processes is still serialised by the native input lock.

## New in 4.37.11

A full release on the 4.37.9 core: the runtime, the launcher and the tools moved, the core and the Metal layer did not.
`frostline update` builds the shared cache again, once (see "Updates").

- **Reads are private by default on a shared box.** A member's device, its screen, tree, logs, recordings and the `frostline run`
  records are readable by its owner only. Before, a team member could read another member's. A folder you name to `strip`, `motion` or `audio --mux` must be yours and hold no links: it is copied into a private
  folder first and read there. A run you cannot read answers "not found", as a missing one does. A single-user box is unchanged.
- **Agents.** `--verify-settle` makes an action wait until the screen and the tree have both settled; `wait-for` ignores the
  text a `type` just entered in its own field (`--include-typed` brings it back); `--surprise-key` answers a repeated settled
  action with a short acknowledgement, about half the tokens; `recipe save --last N` turns the last N steps into a recipe.
- **`dev`:** `down` keeps the fetched checkout for the next `dev`; `down --purge` removes it. A change to a `native:` path in
  the project file refuses a JavaScript reload and tells you to rebuild.
- **From a laptop:** a secret you upload with a call stays in a folder only you can read and is removed when the call ends.
- **Runs.** One entry point starts the app and the test runner. The runner no longer wakes to poll while it waits. The shared
  cache is kept across a kit that does not change what it was built from. A run records the memory and task budget of its unit
  at its end (`memory.peak`, `pids.peak`, any OOM kill), and `run show` names a cgroup OOM kill.
- **Known:** the receipt a test run leaves for the DNS-SD daemon is missing when the run exits early (also in 4.37.10); the
  fix is not in this release. `appearance dark` on Ice Cubes still gets no answer from the host (it works in Settings).

## New in 4.37.10

A full release on the 4.37.9 line: the runtime, the launcher, the installer and the tools all moved. The core and the
Metal layer are the same as 4.37.9's. `frostline update` builds the shared cache again, once (see "Updates").

- **The installer checks the kernel first.** The runtime needs the kernel's `PROCMAP_QUERY` call (Linux 6.11 or newer):
  without it no app ever draws. On Ubuntu 24.04 use the HWE kernel (`linux-generic-hwe-24.04`) or your cloud's rolling
  kernel (for example `linux-azure`, `linux-aws`); the installer names the package and stops before it changes anything.
- **One agent, one session, one device.** `up` makes a device that belongs to the calling session, and a call without
  `--device` goes to that session's device, not to an account-wide default. When an agent's connection closes, a keeper
  takes its device and its services down after a short grace. `up --from DEVICE` starts a new device with a stopped device's
  saved app data (also as `from` over MCP). On a team box the saved app data is kept per device inside one account.
- **`dev`:** `--ref` takes a pull request number, a second `--ref` switches the checkout in place, and `--app` and
  `--backend` pick the project's app and backend. `--settle` on `restart-app` (or `settle_s` in the project reload section)
  sets the pause between reloads; the default stays 20 s.
- **`compare`** runs one flow on two builds as a check before a merge: `--base-app`, `--head-app`, `--flow`, `--deadline`, and
  noise filtered by the shape of a label. It runs in your `frostline` front as you, one call per pass, so it also works through a context.
  The builds are not copied: the passes run whatever is at the two paths then, so a rebuild during the compare changes what runs (the `sha` in the
  report is of the bundle when it started). A file only its owner can read (mode 0600) inside a bundle or the flow's tree is left out of the upload.
  `--out` may be absolute. Ctrl-C stops with exit 130 and keeps the passes done so far.
- **`capture` and `flow`:** an app's clock runs in real time unless you ask for a slowed one; `flow --lead-first` is on by
  default for a host that booted under 30 minutes ago (it is opt-in later).
- **`run`:** an exception in a script is one documented error class, `script-error`, with the Python class in `exception`.
- **Test runs host the same services as `up`** (location, keyboard), so an app that waits for them is not stuck on a test
  route. ActivityKit's daemons (`liveactivitiesd`, `chronod`) run as system jobs, so Live Activity rows have their text.
- **Fewer leftovers.** Two devices that start in the same second no longer race for the stable simulator root's mount; the
  display-process copies a SIGKILLed runner left behind are removed; a launch that lost its control folder says so and what
  to do. The kit's bytes no longer depend on the build machine's umask or CPU list, and a rebuilt prebuilt store no longer
  moves them.

### Known in 4.37.10

- **Run the installer again after `frostline update`.** The sudoers rule that keeps your per-call `FROSTLINE_*` settings
  across the installed command's sudo hop is written by the installer, not by the update. Until you run
  `sudo bash ./install-canon4.37.10.sh --yes` once more, those settings are dropped as before.
- **`appearance dark` on Ice Cubes gets no answer from the device's host** (`applied_scenes` 0); it works in Settings. The
  answer now carries the class `no-effect`. The same on 4.37.9.1.
- **A machine whose kernel lacks `PROCMAP_QUERY` cannot install.** The Ubuntu 24.04 GA kernel (6.8) and the `-lts-24.04`
  kernels are in that group; the HWE kernel is not.

## New in 4.37.9.1

Newer tools on the 4.37.9 runtime: the core, the prebuilt files, the launcher and the installer are byte-identical to
4.37.9, so an update keeps the shared cache and takes seconds (33 s on our 8-CPU machine; back and forward again 2 s
each).

- **Your default device is remembered.** `up` saves the device it started; commands without `--device` then go to
  it. Read "Known in 4.37.9.1" before several agents share an account.
- **Errors an agent can branch on.** A failure of `screenshot`, `push-file`, `ocr`, `dev`, `multitouch`, `bench` or
  `help` is now one JSON object with a documented error class and exit status: the twelve gaps that a generated suite
  of about 2,000 calls (every verb and option, through the command line and MCP) had found in 4.37.8.4 are closed.

### Known in 4.37.9.1

What "Known in 4.37.9" lists still holds; none of it was measured again for this release except the journal line
(the command line still writes no journal rows, MCP does).

- **Several agents in one account: pass `--device NAME` on every call.** A call without it goes to the device of the
  account's latest `up`, whoever ran that: after `frostline --device a up AppA` and `frostline --device b up AppB`,
  `frostline status` answers for `b`. An agent that leaves `--device` out can end up driving another agent's device.
- **One account runs an app on one device at a time.** `up` of an app that is up on another of your devices answers
  `busy` (its saved data is in use).
- **`bench` stopped by `--deadline` leaves its device up** until that device's minutes end (nine minutes in our run).
  Until then a launch that must run alone is refused, and the refusal names that device.
- **Every command starts about 4 ms later than on 4.37.9** (the start-up probe: 185 to 191 ms against 174 to 187 ms on
  our 8-CPU machine); `screenshot` took 247 to 253 ms against 230 to 250 ms.

## New in 4.37.9

A full release on the 4.37.8 core: the core is byte-identical to 4.37.8's; the launcher, one compiled runtime source, the
tools and the installer changed. The update builds the shared cache again, once (see "Updates").

- **Smaller machines.** The installer accepts a machine with 8 GiB of memory and 45 GB of free disk (before: 15 GiB and
  80 GB). Under 12 GiB it warns and goes on; 16 GiB is still the size we test most. It refreshes the package lists once
  before it installs a missing package, and when a package step fails it prints the command to run by hand.
- **The picture keeps up with fast input.** A run of swipes or other fast actions used to leave screenshots, `look`
  pictures and recordings on an old frame for up to half a minute while the app went on working ("Known in 4.37.8.3").
  While an app is over its request budget the device now takes a frame every 100 ms. In our check, 200 swipes of a
  Settings list one after the other, the picture changed with the list after every one of them.
- **Web content has its accessibility roles.** System framework links that the runtime keeps in a separate image now
  reach the app's view of the runtime, so WebKit pages answer with their roles (links, headings, text fields) in
  `ui-tree` and in UI tests.
- **Maps draw in UI tests.** The app under a UI test now gets the system's on-demand jobs (the map tile service among
  them), as an app started with `frostline up` already did.
- **Device settings at launch.** `frostline up APP --reduce-motion on`, `--non-blinking-cursor on`, `--autocorrect off`
  and `--prediction off` set the matching iOS setting for that device before the app starts.
- **The background cache build gets out of the way sooner.** After a launch it stays paused for 25 s (before: 300 s),
  for at most 120 s per build (before: 420 s), and it uses every CPU while no app is starting (before: a quarter of
  them). What that came to on a 4-CPU machine is under "Updates".
- **An interrupted check of the runtime layer keeps its result.** A launch that ended during the check used to make the
  next launch walk the whole layer again (2 to 40 s); now only a completed check that finds a difference does.
- **`frostline up` says where the time went**: preparation, device boot, install, launch, first frame and settling, and
  whether this launch had the shared cache.
- **Over the laptop client's MCP server, `take` and `record` save into a folder on the laptop.** Give the `cli` tool a
  laptop folder; `record --stop` with the same folder brings a background recording back. (From the laptop client's
  command line `record` does the same and `take` does not yet: see "Known in 4.37.9".)
- **A `--native` take that cannot fit is refused before it starts**, with the arithmetic (frames x bytes against
  `--max-mb`) and the longest duration that fits (at 3x with the default `--max-mb`: 5.3 seconds).
- **`up` used the Metro URL the app had stored** (that release's packager route), and a Metro address that refused the
  connection failed in half a second with the address instead of reporting a ready app.
- **Flows on several devices at once.** The `flow` command takes `--devices N` with a folder of flows: it runs them on N
  devices at once and merges the results (JSON and JUnit). It is for a CI machine: it needs the shard accounts (`fl-shard-1` to `fl-shard-4`) and enough CPUs, and says
  so when they are missing. Measured on 8 CPUs, 20 flows: 75.6 s on one device, 33.9 s on three.
- **A tap on a text field that already has the focus passes in a flow**, and an input command says when the screen it
  acted on may be stale.
- **The agent skill page is 11.7 KB (before: 26.4 KB) and the MCP tool list 8.4 KB (before: 12.0 KB)**; the reference
  topics moved behind `frostline help TOPIC`.
- **A member's `--app NAME` and a recipe's `app:` resolve only to apps that member may read**, from any folder.
- **With `--devices`, a failed flow no longer fails the flows after it**: the app is relaunched before the next flow,
  and a flow that another device ran after its own device was lost is reported as recovered, not as a failure.
- The source archive that goes with the kit is rebuilt: its patch headers changed, the source itself is 4.37.8's.

### Known in 4.37.9

What "Known in 4.37.8.4", "Known in 4.37.8.3" and "Known in 4.37.8" list still holds, with two changes: the line about
the picture that stops updating is fixed (above), and a `--native` take that cannot fit (95 seconds at 3x among them) is
now refused before it starts instead of ending early. Not measured again for this release: the T3 Code relaunch line,
the DuckDuckGo and Avalonia lines.

- **A native take under `--time-scale` can still lose the picture** (1 of 9 in our runs, cause not found); the take's
  receipt shows the frame count against the app-time window. A take of presented frames can too: of two 95-second
  takes at time scale 6 on this release, one had frames to the end and one had none after 36 seconds, with no throttle
  line in the log.
- **The first update to 4.37.9 takes minutes, not seconds**, and apps start without the shared cache until the
  background build is in (see "Updates").
- **`frostline take OUT` on the box still writes as the Frostline service account** ("Known in 4.37.8.4": a folder under
  `/tmp`), and from the laptop client's command line `take` with a laptop folder is refused with that same advice. Over
  the laptop client's MCP server it saves on the laptop.
- **The journal is still complete over MCP and not from the command line** ("Known in 4.37.8.4").
- **A machine with less than 12 GiB of memory installs and runs with a warning.** We measured one install and the
  first app on a 4-CPU machine with 7.7 GiB and 45 GB free (614 s, as on 16 GiB); we have not measured how many devices
  it runs at once.

## New in 4.37.8.4

Newer tools again on the 4.37.8 runtime: the core, the prebuilt files, the launcher and the installer are byte-identical to
4.37.8.3, so an update keeps the shared cache and takes seconds. Most of it is the loop an agent repeats while it works on
an app: start what the project needs, act, see what changed.

- **`frostline type "text" --into "Search" --submit`** taps the field, types and presses return in one call; `--replace`
  replaces what the field held. A password field is the label `look` prints for it, `<secure field>`. Over MCP, `type`
  takes `into`, `submit` and `replace`.
- **`frostline take /tmp/take1 --step 'tap-label "General"'`** records while the steps run, stops when the screen is
  still and returns numbers (frames, changes, when the screen was still), flags (a flicker, a gap between frames, a late
  change) and one strip of pictures at the change points. A step is something done to the screen, or a look at it (`tap`,
  `tap-label`, `type`, `key`, `swipe`, `pinch`, `back`, `rotate`, `wait*`, `expect`, `find`, `look`, `ui-tree`, `ocr`,
  bare `screenshot`), on the take's own device, and names no file: `--step 'remove ...'`, `--step apps`, `--step 'screenshot PATH'` and the like are refused. `--assert` checks them without a picture
  (`--assert 'no:flicker'`, `--assert 'still_at<=1500'`); a failed check ends the take with error `expectation`. `--map`
  adds one picture of where the screen changed.
- **MCP handles execute requests in order on each connection.** Use a separate connection for independent work
  on another device while a long script is running.

- **`--minutes` is host minutes at every time scale, and both clocks are shown.** `frostline up MyApp --minutes 240 --time-scale 6`
  lives 240 minutes on the host, which is 40 minutes on the app's clock; `up` says so, and `status` gives `remaining_s`
  (host) and `remaining_app_s`.
- **`status` carries `limits`**: how long a take may last, megabytes per frame at each recording scale, and the time the
  session has left on both clocks.
- **Every failure names its kind.** No result says only `error`: a failure carries a class from one list (`usage`,
  `timeout`, `disk`, `not-found`, `internal` and the others) and a sentence. With `FROSTLINE_JOURNAL` set to an absolute
  path, every MCP call appends one line to that file (the verb, when, how long, bytes returned, the error class), and
  `frostline report --usage` sums it per verb.
- **A killed recorder of a `--native` take no longer leaves the device writing.** The device stops when the recorder is
  gone, `status` shows the raw frames it left (`orphaned_raw`), `frostline gc --yes` removes them, and `record --stop`
  returns the video encoded until then.
- **The up-front arithmetic of a `--native` take counts presented frames.** `--fps` thins the video, not the raw frames
  that `--max-mb` counts, and the check before the take now says so.
- **On a shared box, `frostline flow FILE --app NAME` works for a member.** It was refused with a permission error
  whenever the name was an added app or `settings` (in every kit since 4.36); a recipe of a project that names its app
  goes the same way, so recipes needed it.
- **A full disk while a flow saves its evidence no longer hides the step's failure.** The result keeps the failure and
  adds which file could not be written and how much room its file system has. `frostline doctor --last` shows the
  free space of each file system the run wrote to.

### Known in 4.37.8.4

What "Known in 4.37.8.3" lists still holds, with three changes: the killed-recorder line and the `--fps` arithmetic line
are fixed (above), and the line about swipes is corrected there (it was the picture that stopped, not the scrolling).

- **`frostline take OUT` writes OUT as the Frostline service account.** Give it a folder under `/tmp` (a folder in your
  home is refused with a permission error). You can read what it wrote; removing it needs an administrator.
- **The journal is complete over MCP and not from the command line.** With `FROSTLINE_JOURNAL` set, every MCP call
  leaves its line. From the command line only the verbs that run in your own account do (in our check `look`,
  `screenshot`); `status`, `tap-label`, `swipe`, `type` and the other verbs that are
  handed to the Frostline service leave none.

## New in 4.37.8.3

Newer tools again on the 4.37.8 runtime: the core, the prebuilt files, the launcher and the installer are byte-identical to
4.37.8.2, so an update keeps the shared cache and takes seconds. Most of it is about recordings ("takes").

- **A take notices that its device session ended, and keeps what it has.** The recorder and `record --status` say
  `session-ended` when the session is over (its `--minutes` ran out, `frostline down`, the app exited), and `record --stop`
  returns the frames captured until then with the reason. Before, the recorder went on saying `recording` over a device
  that was gone, and the stop could end with nothing.
- **A take that cannot fit is refused before it starts, with the arithmetic**: seconds x time scale against the 1200 s a
  take may last on the host, against the time the session has left, and (with a frame-rate cap) frames x megabytes
  against `--max-mb`. The message says what does fit. `--fps N` (or `--every MS`) keeps at most N frames per app second.
  Disk checks account for the native scratch and output on the same filesystem, and reserve room for the team member’s staged take and its copy.
- **A `--native` take is encoded while it records.** `record --native` writes `video.mkv` as the frames arrive; the
  result's `encode` says how many frames were encoded, how many the encoder could not keep up with, and its CPU time per
  frame. `record --stop` no longer waits for an encode, and a take that ends early for any reason has a finished video.
  **This changes what a native take leaves behind: a video, not one PNG file per frame.** Pass `--quality full` for the
  PNG frames. Takes that need the frames choose it themselves (`--strip`, `--slowmo`, `--trim-idle`, `--video-format`).
- **Expo and React Native development builds use the shipped extension.** Start Metro on the same machine as
  the Frostline command, then run `frostline rn up MyApp --port 8081 --wait-for Home`. Use a label from your app's
  first usable screen. Keep the command running while you drive the device.
  Use a normal SSH context from a laptop. If your key uses a forced command, run Metro and the command on the box
  in a direct member shell. The Go client will remove this limitation with HTTPS forwarding and the `forward` token scope.
- **`tap-label "<secure field>"`** and `wait-for` accept the label that `look` prints for a password field.
- **Errors are sentences.** An unexpected failure no longer reaches you as an exception text such as
  `KeyError('still_region')`, and a record folder that is not on the Frostline machine says that paths are on that machine.
- **`wait --for quiet [--hold S]`** waits until the whole machine is quiet: no background job, none queued and no device
  up, for S seconds in a row. `quiet` used to be another name for `background-idle`: with a device up it now waits.
- **MCP:** `flow` takes `app` (the app a cold `launchApp` starts) and `up` takes `app_args` (launch arguments, in order).
- **A Metro launch of an app that carries the Expo dev menu** gets three launch arguments that switch the dev menu's
  onboarding sheet and floating button off (`-EXDevMenuShowsAtLaunch NO`, `-EXDevMenuIsOnboardingFinished YES`,
  `-EXDevMenuShowFloatingActionButton NO`), only when the bundle contains the dev menu and its Info.plist does not set
  them; your own `--app-arg` still wins. The kit's launcher already passed the same values on its own Metro route, so
  there nothing changes; what is new is that they are ordinary launch arguments you can see and override.
- **The help topic `loop`** (`help loop`, a topic of `frostline help`; over MCP the help tool with verb `loop`) and a block on the agent page show the edit loop and the one-call form of the sequences
  agents repeat. `up` and `status` name the recipes a project keeps in `.frostline/recipes/`.

### Known in 4.37.8.3

- **Relaunching the T3 Code sample stalls at "Connecting"** when the paired server advertises LAN or tailnet addresses
  the box cannot reach (for example a server reached through an ssh tunnel). When a tunnel carries the server, start it
  loopback-only (`t3 serve --host 127.0.0.1 --port 3774 ...`); the app then keeps the address it paired through instead
  of dialing the advertised ones.
- **A 95-second `--native` take at 3x still does not fit.** The device writes every presented frame uncompressed first
  (12.6 MB each at 3x); the default `--max-mb 4096` is full after about 325 frames, and the take ends there with
  `ended_by: max_mb` and a playable video of what it has. What does fit in 95 seconds: a take of presented frames (the
  default, without `--native`). `--native --scale 2` holds four times as many frames as 3x (5.6 MB each, about 730):
  that was 28 seconds of a screen that never stops moving and 45 seconds of a list scrolled by hand, so it fits a longer
  take only when the screen is still most of the time. Raising `--max-mb` works as far as the disk goes: 95 seconds of
  constant motion at 3x can be 15 GB. Bounding the raw frames needs a runtime change, planned for the
  next full release.
- **`--fps` does not shrink what a `--native` take writes to disk.** It caps the frames that are kept and encoded; the
  device still writes every presented frame raw, and `--max-mb` counts those. The up-front arithmetic of a native take
  with `--fps` counts the kept frames, so such a take can pass the check and still end at `--max-mb`.
- **`--release-raw` is off by default; leave it off.** Freeing the raw frames while a take runs stalled the device's
  frame writer in 5 of 5 takes on a test build of these tools.
- **If the recorder of a `--native` take is killed** (killed, not stopped: for example by the out-of-memory killer), the
  device goes on writing raw frames until its session ends, and the file stays behind in the state folder
  (`/var/lib/frostline/tmp/native-rec-*`; 3.4 GB after 14 seconds in our check). `frostline gc` does not list it: after
  `frostline down`, an admin removes that folder by hand. `record --stop` on such a take now answers within seconds with
  what is left; before, it waited a minute and failed without a reason.
- **The picture can stop updating for a while after many actions close together.** Every app has a budget of requests
  to the system's scene host: 64 at once, refilled at one a second. A run of swipes or other fast actions can use it up
  (after 20 to 40 swipes of a Settings list in our checks, after as few as 4 with short swipes). While it is empty the
  app goes on working: taps and swipes arrive, the list scrolls and `ui-tree` is right, but screenshots, `look` pictures
  and recordings show the last frame drawn before. It recovers by itself when the app has been quiet long enough for 16
  requests to refill (within about 30 seconds in our checks); no new session is needed. Under `--time-scale N` the
  budget refills on the app's clock, N times slower on the host, so a busy slowed take may not recover before it ends.
  The fix is a runtime change, planned for the next full release. (An earlier text here said swipes stop scrolling: the
  scrolling went on, the picture did not.)
- **A native take without `--quality full` has no PNG frames**, so no contact sheet can be cut from it afterwards. Record
  with `--strip`, or with `--quality full`, when you want a strip.

## New in 4.37.8.2

Newer tools again on the 4.37.8 runtime: the core, the prebuilt files and the launcher are byte-identical to 4.37.8.1 and
4.37.8, so an update keeps the shared cache and takes seconds.

- **A failed `frostline test` says why.** The result, on the command line and through MCP, names the first failing test
  (`failed_test`) and step (`failed_step`) and carries XCTest's own failure text (`failure_text`, also in `message`).
  `evidence` is the path of the run's summary in the run record; the record belongs to the service account, so from your
  own account pass `--junit PATH` for a copy of the results. Before, a failed run could say `ok: false` and nothing else.
- **`look` lists up to 50 labels (it was 20) and never drops labels silently.** On a screen with more than the limit it
  keeps the buttons of navigation bars, tab bars, toolbars and alerts, says "N of M labels shown" (`labels_note`), and
  `look --all-labels` (MCP: `all_labels: true`) lists every one. A default `look` lists what a person sees once: it
  leaves out views covered by a sheet or another view, keyboard keys, text that is only an identifier and repeats of a text
  already listed, and `labels_note` says how many of each; `--all-labels` lifts the limit and keeps that filter, `--raw`
  turns the filter off.
- **`ui-tree --compact` and the terminal tree read in screen order**, top to bottom, so the controls of a presented sheet
  come where they are on screen and not after everything under the sheet. `ui-tree` without `--compact` keeps the tree's
  own order in JSON.
- **Screenshots are opaque.** `screenshot`, the picture of `look`, `record` stills and report pictures are RGB PNG files
  without an alpha channel. A capture of some Metal apps had the colours with alpha 0, and viewers showed it blank.
- **`frostline add` takes your own private archive.** An app archive that only you can read (mode 0600) is accepted when
  you name it. Somebody else's private archive is refused with "Ask the owner for a copy your account can read, then add
  that copy."
- **A refused `sudo -u frostline frostline up --app PATH` says why** (see "Known in 4.37.8": the refusal itself is by
  design).

## New in 4.37.8.1

Newer tools on the 4.37.8 runtime: the core, the prebuilt files and the launcher are byte-identical to 4.37.8, so an update
keeps the shared cache and takes seconds. What changed is what the `frostline` command and its MCP server tell you.

- **`frostline wait --for cache-ready` is right after a fresh install.** It answers when the cache of the installed kit and
  runtime is admitted, without a launch first, and it no longer takes an older kit's cache for the current one.
- **A cache build that fails says so.** `status`, `doctor --host` and a launch name the reason and the command that fixes
  it, and `wait --for cache-ready` stops at once instead of waiting out its timeout.
- **A wait that fails helps you retry.** `wait-for` names close visible labels (`near_matches`) and a command to try;
  `wait-stable DURATION --whole` wants every pixel still for the whole duration, the status bar included; a flow can wait
  for a label to appear before it checks that it went away.
- **An app that exited is reported as such.** `status` and `run show` report when the exit was observed and show the
  last log lines. They include the signal or exit status when the runtime recorded it. An action such as `tap` fails
  before it sends input.
- **`look` keeps what it saw when a screen has no labels** (the unlabelled nodes and why they were left out), and labels
  that belong to another process's sheet say who owns them. `tap-label` prefers the match you can act on over covered text.
- **One MCP tool from the shell:** `frostline mcp` takes `call TOOL '{...}'` and runs that one tool the same way an
  agent's client would (for example `call status '{}'`).
- **XCTest:** a test whose launch stage or controller exits stops with that reason instead of waiting out its bound; MCP
  `test` takes `same_path` mappings.
- **`frostline add`** refuses a name that is too long before it stages anything; `doctor` names the namespace permission
  when a launch failed for lack of it.
- The tools clean up their temporary folders.

## New in 4.37.8

A full release on top of 4.37.7.2: a new runtime core, a new Metal layer, UI-test fixes and a faster install. Every number
below was measured on the installed kit with the shared cache in use, on our 8-CPU test machine unless it says otherwise.

- **.NET apps start.** A memory alias made with `vm_remap` kept its source's execute permission on XNU and lost it here, so
  .NET's trampoline pages faulted at launch. Two .NET samples that exited at launch on 4.37.7.2 (a MAUI task app and the
  eShop client) now reach their first screen (22 s and 17 s). One Avalonia sample still does not start: it used to fault,
  it now ends in a .NET abort before its first screen (see "Known in 4.37.8").
- **Apps that ask the host for memory statistics get real answers** (`host_statistics64`, the memory sysctls): before, they
  read zeros, and Finamp did not start on that; it does now (all six steps of our Finamp check pass).
- **More of Metal.** `fillBuffer` takes any byte range (a whisper.cpp sample aborted at launch; it now loads its model).
  ASTC textures are decoded when they are uploaded, so MapKit draws its ground, streets, labels and places (seen in a GPX
  tracker app: Apple Park with its street names). RealityKit's PBR shader translates.
  A shader function Frostline cannot translate yet is replaced by one that draws nothing instead of crashing the app: the
  run's limits name each one (`metal-shader-untranslatable`, with the function and the reason; `frostline run show`). A
  RealityKit sample that faulted at launch now starts with its controls and an empty 3D view (7 such functions).
  `FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_STUB=0` brings the old behaviour back.
- **Python apps that load MapKit at run time** (BeeWare/Toga `load_library("MapKit")`) get the Metal layer by themselves.
- **When the runtime server dies, every process of the device ends with it** (within a second: 0 of 11 alive at +1 s, three
  kills). Before, some kept running until `frostline down`.
- **The UI tree follows Apple's "hittable".** `frostline ui-tree --hit` marks every element `hit` (a tap at its centre
  reaches it) and, when it does not, `hit_by` (what receives the tap instead); a tap by label picks the hittable element
  (`--strict-hit` refuses the others, as XCUITest does). What a sheet covers stays in the tree and is not hittable, as on
  Apple's simulator; the 4.37 switch that removed covered elements is gone. On Settings' first screen: 33 elements, 31
  hittable. `FROSTLINE_CHILD_ENV_FROSTLINE_TREE_HIT=0` turns the check off.
- **Context-menu subtitles are drawn.** The second line of a UIKit context-menu item was a transparent box.
- **A cleared app's first map has its "Legal" link.** `--clear-state` also wiped the map service's own cache, which the
  simulator keeps with the device; it now lives with the device here too.
- **UI tests (XCUITest):** the app under test gets the glass effects and one English QWERTY keyboard; it also gets its app
  group containers, so apps that open one at launch (Wikipedia, NetNewsWire) no longer exit one second into every UI test
  (`FROSTLINE_CHILD_ENV_FROSTLINE_UITARGET_APP_GROUPS=0` is the off switch). A test run starts the location daemon only when
  the app asks for location (app launches start it up front, as before).
- **Install is faster and unpacks while it downloads.** Three fresh installs each on one new 4-CPU machine, alternating:
  4.37.8 646 / 640 / 654 s, 4.37.7.2 675 / 682 / 646 s (median 646 s against 675 s). There is no DMG on disk any more
  (about 7 GB less written). Setup falls back to the DMG path when the layout is unavailable or disagrees with the
  download. The setup record
  (`cache/runtimes/*.setup.json`, `unpack_mode`) says which one ran.
- **The laptop client is in the kit.** `frostline client` on the box prints the one command that installs the client on a
  laptop and points it at this box; `--script` prints a self-checking installer.
- **This update rebuilds the shared cache once** (the runtime core changed). Measured: the update itself 187 s, the new
  cache ready 132 s after the first app started, that first app in 13.7 s. With the cache in use an app's first launch on
  the new core costs nothing extra (the eShop sample: 17.4 s, then 17.3 s). Launch times against 4.37.7.2, eight apps, one
  after another: +0.3 s median (-0.5 to +1.4 s). Rollback and forward take 25 s each.

- **On our boards:** the 27-app board: all 27 usable, 25 of 26 core flows pass first time (as on 4.37.7.1). The 34-app
  start bar on one machine: 32 start, against 29 on 4.37.7.2. The 78-app parity board against Apple's simulator, run on
  two machines: 382 of 583 and 379 of 582 steps agree (4.37.7: 304 of 578 and 295 of 565); 70 steps are fixed on both
  machines, none is worse on both. The 9-app parity gate: 49 of 60 steps agree (4.37.7: 46 of 59); one step is excused by
  name, because Apple's reference capture of it is a picture of the Home screen.

### Known in 4.37.8

- **DuckDuckGo exits on about 2 launches in 100** (3 of 146 launches on 4.37.8) with a fault in the speech-recognition
  availability callback; relaunch works. It is also seen on 4.37.7.2 (1 of 150 launches, the same fault value), so it is
  not new in 4.37.8.
- **`sudo -u frostline frostline up --app PATH` is refused, by design** (since 4.37.7.2). A call under `sudo` carries
  your account's name, so it counts as yours, and a path you name must be staged by the `frostline` command: otherwise
  the service account would open files for you that your account may not read. From 4.37.8.2 the refusal says so: "input
  needs a member-produced snapshot; sudo preserved your member identity. Run the frostline client from your account to
  stage the input". (A path your own account cannot read is refused one step earlier: "an input must be in your own
  stage or readable by you".) What works: `frostline up --app PATH` from your own account; and a job that runs as the service
  account itself, with no caller name (its own cron or unit, or a script that drops the name: `sudo -u frostline env -u
  SUDO_USER -u SUDO_UID -u SUDO_GID -u SUDO_COMMAND FROSTLINE_STATE=... /opt/frostline/bin/frostline up --app PATH`),
  launches from any path that account can read.
- **An Avalonia sample (ControlCatalog) does not reach its first screen**: a .NET abort, no native fault (one launch on our
  8-CPU machine; on 4.37.7.2 it exits with a native fault).
- **Install takes 646 s on a 4-CPU machine**; the goal is 600 s. (4.37.9: 614 s, one install, on a 4-CPU machine with 7.7 GiB.)
- **In-process psynch is still off by default** (`FROSTLINE_CHILD_ENV_DARLING_PSYNCH_INPROC=1` turns it on for a device).

## New in 4.37.7.1

A small release on top of 4.37.7: three fixes for things 4.37.7 listed as known issues, and one for team boxes. Nothing
else changes (same runtime core, same compiled parts).

- **Sessions of any length start.** On 4.37.7 and earlier `frostline up --minutes 61` and anything up to 1439 failed at
  launch with a DNS-SD error (the device's DNS helper refused the session length; 60 and 1440 worked). Every length from
  1 minute to 24 hours now starts.
- **A dead simulator server is named.** If the simulator's server process dies, the run record now says so
  (`server_death` in the run's `result.json`: the signal or exit status and when), and `frostline status` and
  `frostline run show` answer `ended` with the reason `server-died` instead of `app-exited`. Run `frostline down` and
  start again; `down` cleans up fully.
- **The guard closes a known way out.** On 4.37.7 code in an app or under `frostline exec` could reach background
  services of the account that runs the simulator, outside the guard. Every app, `frostline exec` and `frostline test`
  now starts through a small root helper that gives it a private view of the machine in which those services do not
  exist. It is still not a hardened sandbox: see "Team members are trusted".
- **This release needs the installer to run once on every box.** The helper is called through one new `sudo` rule, and
  only the kit's installer writes it. `frostline update` runs the new kit's installer, so a box updated that way has the
  rule. A box whose kit was put in place any other way (files copied by hand, a restored disk image, a pointer changed
  by hand) must run the kit's installer once: `sudo bash ./install-canon4.37.7.1.sh --yes --kit KIT.tar --keep-prev`.
  Without the rule `frostline up` and `frostline exec` stop with "run the kit's install.sh again" and start nothing.
  `frostline update --rollback` to 4.37.7 and forward again keep the rule (no installer runs, none is needed).
- **Team boxes: a member can run the runtime's own tools with `frostline exec`** (`frostline exec -- /usr/bin/xmllint
  --version`, for example). 4.37.6.1 and 4.37.7 refused them with "needs a member-produced snapshot". A program reached
  through a member's own mapped folder still never counts as a runtime tool.

## New in 4.37.7

- **Apps see the network.** An app used to see only the loopback interface: no Wi-Fi or wired interface, no IPv4, no DNS
  settings. The simulator's network-state service now runs with the Linux host's interface, addresses, router and DNS
  (re-read every 5 s), so reachability checks answer "connected" and the keyboard's Dictate key is built. Path monitors
  (`NWPathMonitor`) still list no interfaces. Off switch: `frostline up MyApp --variant nonetstate`.
- **Glass fixes at the 3x default:** a search
  field shown over other content keeps its icon, text and clear button sharp; only the tinted buttons of a bar group are
  tinted (back, gear and Done were all filled blue); a bar presented over another bar draws its own buttons. Our glass
  score against Apple's simulator is unchanged (mean difference -7.75, nothing worse).
- **A new blur for the selected tab pill is in this release but off.** It removes a pink edge the pill casts over a
  coloured poster, but in some apps it drew the pill as a dark capsule, so the old blur stays the default. To try it:
  `FROSTLINE_GLASS_GAUSS_ORIGINAL=0 frostline up MyApp`.
- **Every launch switch reaches the app.** A switch set as a plain variable (`FROSTLINE_GLASS_NATIVE=0 frostline up ...`)
  was dropped for about 60 switches added since the list was written; the names now come from the launcher itself. The
  `FROSTLINE_CHILD_ENV_<NAME>` form still works.
- **Higher fixed limits, and a line when one is hit:** 64 layers per scene (was 8), more scenes and view-service inputs;
  each hit writes a `frostline-limit-hit` line that `run show`, `status` and `doctor` put first.
- **Metal:** shaders that use integer min/max/abs/saturating operations, and Metal 3 bindless textures (a texture handle
  stored in a buffer), now translate.
- **The app guard also blocks abstract sockets and signals** to processes outside the app's own device (Landlock, on
  kernels that support it). It is still not a security boundary: see "Works, with caveats".
- **New commands and options (tools):** through MCP, `tap_label` and `type` take `strict` and `no_wait`; `screenshot --native` without a path writes a file;
  `status` says `app-exited` when the app's process is gone but the session is still up (it said `ready`).
- **What we measured on 4.37.7:** our 9-app comparison with Apple's simulator: 46 of 59 steps agree (45 on 4.37.6), 57 of
  57 hittable, no hittable check fails here that passes on Apple's. Our 27-app board: all 27 usable, 25 core flows pass
  on the first try (24 on 4.37.6), no stalled launch in 36. Update from 4.37.6.1: 3 min 16 s on our 8-CPU box (the
  runtime changed, so the shared cache is rebuilt in the background, about 3 minutes there, 7 on a 4-CPU box); first
  app after it 13.5 s. One device costs about 60 MiB more memory than on 4.37.6 (the network-state service).
  Speed and memory (our performance census: launch, idle CPU, memory, scrolling and command times for three apps at
  both screen scales, on a 4-CPU box): every number within 5 % of 4.37.6 measured the same day on the same box. **The
  census' density stage (how many devices fit on one box) was not scored on this release**: the test box was short of
  disk. Install on a fresh 4-CPU cloud machine, three installs each, alternating: 4.37.7
  676 s (median; 676, 658, 690), 4.37.6.1 662 s (637, 666, 662): 2 % slower, inside our 5 % rule.

## New in 4.37.6

- **The iPhone's 3x screen is the default.** An app gets a 1206 x 2622 px screen, as on Apple's simulator, and
  `screenshot --native` and `record --native` give the 3x picture; taps, the UI tree, `screenshot` and `record` stay
  in 402 x 874 points. `frostline up MyApp --scale 1` opts out, and `frostline test` takes `--scale` the same way. Apps
  that draw their whole screen on the GPU (Flutter, games, and apps whose own code links SpriteKit, GLKit or OpenGL ES
  without SwiftUI) get 1x by rule; after 4.38.6 a SwiftUI app with a GL view (Yattee) and Compose Multiplatform apps are
  3x, which agrees with Apple's simulator on more steps (Yattee 8 to 10 of 11; BikeShare, PeopleInSpace +2). What we measured at the default: on our 9-app comparison with Apple's simulator 45 of 59 steps agree (38 on
  4.37.5 at 1x), every step Apple's simulator reports hittable is hittable here (57 of 57), and no hittable check
  fails here that passes on Apple's. One of the 14 steps that differ is a timing difference of our test harness, so
  the honest figure is 45 of 58 comparable steps, 78 %; the other 13 are ours to fix. Launch time on an idle machine, eight apps launched in turn on this release and on 4.37.5: 0.09 s slower
  in the median, no app 2 s slower. With four devices at once (our board, three runs) the first screen came after
  10.7 s in the median (13.0, 10.5 and 9.8 s per run; the first run started right after the update) against 11.4 s
  on 4.37.5.
- **A UI test finds the keyboard's keys hittable at 3x.** At 3x `isHittable` was false for elements outside the app's
  main window (the keyboard's shift, return and dictation keys: 20 checks on 3 apps). The hit test is now answered by
  the screen server. If a UI test's `isHittable` differs from 4.37.5, `FROSTLINE_CHILD_ENV_FROSTLINE_AXSW_CONTEXT_AT_POINT=0`
  in the launch environment switches the new hit test off: tell us when you need it.
- **UI tests of web-view apps no longer hang.** An app with web views started a helper process per view, and each
  helper registered as an app with the accessibility server, so XCTest waited on processes that never answer. Helpers
  are no longer listed as apps, and an app may hold 16 such service connections.
- **`frostline up` returns when a system alert is on screen at launch.** An app that asks for a permission before it
  draws (NetNewsWire's notification alert) was "ready" only after a 10 s fallback. `up` now returns with
  `ready_by: system-alert` (NetNewsWire: about 21 s before, 9 to 10 s now). `FROSTLINE_READY_ALERT_S=0` restores the
  old wait.
- **Maps in apps that draw them with Metal:** the globe, the star field and the venue shaders of our MapLibre sample now
  compile and run (4 of its 69 shader libraries failed), and street and place names draw. Pin artwork is still
  missing: see below.
- **The device has your time zone.** It follows `TZ` of the calling account, else the machine's zone (it was always
  UTC); `frostline up MyApp --timezone America/New_York` sets one.
- **Accessibility settings persist across launches** (Reduce Motion, Bold Text and the like set in Settings or by a
  test were lost at the next launch).
- **`frostline appearance light|dark`** switches the running device, status bar included, and survives `relaunch`.
  The MCP server has the same tool.
- **Commands for a job that runs without a person:**
  - `frostline wait --for ready|device-gone|file PATH` waits for one condition, so no loop around `status`.
  - `frostline ps` lists your devices and anything left over; `frostline down --all --wait` stops them and checks.
  - `frostline run show`, `run list` and `frostline logs --run ID --service NAME` read a run's record and logs without
    `sudo`.
  - `frostline look` gives the picture and the labels on it in one call; `frostline stats --seconds 5` gives one
    measured window (frame rate for an app that draws with Metal, from the frame statistics every launch has now, what the screen showed, memory, CPU).
  - `frostline gc` shows what old run records can go and frees them with `--yes`; `frostline doctor --host` lists the
    disk floor, the CPU check and every host tool a command needs.
  - Run and launch records no longer pile up. A launch removes its temporary `view-record-lists.json` when it ends (about 39 MiB
    each; 207 soak launches had kept 7.9 GiB). If the launch's own check of that file fails, the file is kept for diagnosis and
    the error names it. Every launch and session end also runs a bounded cleanup (at most once in 10 minutes, a few seconds of work
    per pass, a large backlog over several passes): whole run and launch records older than 24 h beyond the newest 20, including
    what is inside them (the kept device audio, `agent-calls.jsonl`, logs), and the oldest records past 4 GiB in all. A finished launch
    record's `stderr.log` over 16 MiB (not the last session's, and not within 15 minutes of its last write) is cut to its first and
    last 8 MiB, on whole lines, with a marker line between that says where the rest was, so one noisy app does not push other
    members' records out. Never a live or
    last session, a launch whose runner may still be alive, or a pinned run. On a team box this is by design box-wide: any member's
    launch triggers the cleanup over every member's records, as the service user. The administrator can change the bounds for the
    service user with `FROSTLINE_RUNS_MAX_AGE_H` and `FROSTLINE_RUNS_MAX_GB` (0 = off), or turn it off with `FROSTLINE_GC_AUTO=0`.
  - Every command takes `--deadline S` and ends with `timeout` (exit 5) instead of hanging.
- **Input commands watch until the screen changed and is still again, and say what happened.** `tap`, `swipe`, `type`
  and the others return `effect` (`screen_changed`, `tree_changed`) with `--settle`, `--expect-*` or `--strict`, and in
  `previous_input` of the next call otherwise (0.1); `--strict` makes "nothing changed" an error
  (`no-effect`, exit 18) and `--no-wait` returns at once. `type` with no focused field and no change fails. A swipe's
  own duration is unchanged; the command returns up to a second later than on 4.37.5 because it waits for the screen.
- **An unmet `expect` hands you its evidence.** The screenshot and tree file are readable by your own account (they
  were the service account's), and the MCP tool returns the picture.
- **`wait-stable` on a screen that keeps moving:** `--or-after S` answers after S seconds with what is still moving;
  `--region`, `--ignore` and `--allow-moving` keep a spinner or a blinking cursor out of the check.
- **`frostline record`:** the first frame is always kept; `--status` reports a running take; `--start-on-motion`
  starts at the first change; a `--native` take's summary says how many frames were presented against a 60 fps motion
  and which `--time-scale` to try. A take in which the screen never changed is now the error `still` (exit 17) with
  one frame kept; `--min-frames 1` accepts it. `--stop` on a take that has already ended answers with its result.
- **The MCP server:** `screenshot` and `record` take `native` and `scale`, `up` takes `scale`, `help` takes a verb,
  `first_hour` is the first-hour path as tool calls, and `look`, `wait`, `stats`, `ps`, `down_all`, `run_show`,
  `run_list`, `gc_plan` and `appearance` are tools (50 in all).
- **A client for your laptop (first cut, in our repository, not in the kit).** One Python file that runs `frostline`
  commands on a box over ssh, syncs sources and proxies MCP. Ask us for it.
- **The serve endpoint is experimental and off by default.** It is an https endpoint for that client with scoped
  tokens (`frostline_serve.py` in our repository). It is not in the kit and nothing starts it. If you run it: loopback only, behind a TLS proxy with timeouts
  and a connection limit, as a member account on a disposable team box, `drive` tokens only for people outside (an
  `install` token needs `--i-know-install-is-experimental`), 40 GiB free on its disk, its audit log shipped off the
  box.
- **Glass:** a menu's platter is no longer brighter than white on a light page, and morphing glass groups draw at
  the native 3x scale.
- **`frostline up` reports progress** on standard error after 15 s when it is not on a terminal (`--quiet` or
  `FROSTLINE_NO_PROGRESS=1` turns it off), states the app's CPU budget (`--cpus N` sets it), and when the launcher gives
  up it prints the launcher's last line.
- **This update rebuilds the runtime view and the shared cache once.** On our 8-CPU machines `frostline update` from
  4.37.5 took 107 and 144 s, and the new cache landed 260 and 490 s after that. `--rollback` took 3 to 5 s.

### Known at the 4.37.6 seal

- **NetNewsWire: adding a feed can spin without ending.** Our board's flow for it passed on one run in three; the
  same flow fails the same way on 4.37.5 on that machine since 11-18. Cause open.
- **Wikipedia's "Save" UI test fails on a slow host** (a 4-CPU machine with other devices running); it passes on an
  idle 8-CPU machine.
- **Map pins have no artwork** in our MapLibre sample (the pin's position and label are right).
- **Wikipedia's selected tab is blank** (the tab bar's selection is drawn in a portal layer we do not draw yet).
- **Apps see no network interface state.** The network works, but an app that asks which interface is up gets no
  answer: the keyboard shows no dictation key, and an app that checks reachability before its first request can fail
  its first fetch after launch (pull to refresh, or `frostline relaunch`). Fixed in 4.37.7.
- **`isinf` in a Metal shader is always false** (shaders are compiled with fast math, as Metal does by default).
- **React Native search bars can drop or reorder typed characters.** `frostline type "text" --via text` types
  correctly there; the key-event route (the default when every character has a key) is the one that garbles, at 1x
  and at 3x alike.
- **About 60 `FROSTLINE_*` launch switches are not passed on by the installed command** when set as a plain variable
  in your shell (22 are). Write the switch as `FROSTLINE_CHILD_ENV_<NAME>=value`, which always arrives. Earlier copies
  of this page named three switches in the plain form that an installed kit drops: the 3x hit test
  (`FROSTLINE_AXSW_CONTEXT_AT_POINT`), the shadow guard (`FROSTLINE_RB_MIN_SCALE`) and the shared-memory limit
  (`DARLINGSERVER_TASK_FD_CAP`); they are corrected above. Fixed in 4.37.7.
- **`frostline run show` of a `frostline test` run does not say the app's screen scale.**
- From earlier seals, still open: Settings > General > About stops Settings; `frostline back` can report success when
  its edge swipe makes an app move on rather than go back.

## New in 4.37.5

- **The iPhone's 3x screen stayed opt-in in 4.37.5: `frostline up MyApp --scale 3`.** A UI test did not find the
  keyboard's shift, return and dictation keys hittable at 3x. That is fixed in 4.37.6, where 3x is the default: see
  "New in 4.37.6".
- **Text no longer goes missing at 3x.** At 3x an app with many layers shares more picture memory with the screen
  server than at 1x, and ran into a limit of 512 shared memory entries per app in the runtime server. Every entry
  after that was refused, so what the app drew later never reached the screen: a search field kept its old text, chips
  were blank, a screen had no text after going back. The limit is now 4,096 per app (the apps we measured need 530 to
  610). `FROSTLINE_CHILD_ENV_DARLINGSERVER_TASK_FD_CAP=N` in the launch
  environment sets it (0 = no limit).
- **A SwiftUI shadow under a near-zero scale no longer uses gigabytes.** A small shape with a shadow under a spring
  `scaleEffect` that passes through zero made SwiftUI's CPU renderer build a shadow mask of (radius / scale) squared
  pixels: one draw went from 0.6 to over 6 GB in seven seconds, and one run of one of our bar apps was stopped at the
  device's 20 GB memory limit. The shadow is now skipped while the scale is below 0.005, where it is smaller than a
  pixel. `FROSTLINE_CHILD_ENV_FROSTLINE_RB_MIN_SCALE=0` in the launch environment turns the guard off.
- **UI tests (XCUITest) see and answer system alerts.** A permission alert was invisible to XCUITest: the test could
  not tap "Allow", and its taps and typing went to the app underneath. The alert is now served to XCTest as
  SpringBoard's, a tap on its button answers it, input under it is held as on a device, and keyboard keys under it
  report not hittable, as on Apple's simulator. Automation Mode turns on, so XCTest gets its automation session.
- **XCTest screenshots show the screen.** They were black. They now also carry the status bar, and the status bar
  stays above an alert's dim as on a device.
- **System alerts look like iOS 26's:** a glass platter and Apple's message opacity. A permission alert also comes up
  sooner after the app asks (0.24 s instead of 0.88 s), which matters to tests that take a picture right after launch.
- **`frostline multitouch --semantics xctest`** plays a pointer path as XCTest does on Apple's simulator: one eased
  move from the first point to the last over the whole time, one event per 60 Hz scan. A three-event swipe replayed
  that way ends where Apple's does (the default `frames` semantics overshot it). `"semantics": "xctest"` in the JSON
  does the same. `frostline multitouch FILE` also works when the file is in a folder the service account cannot read
  (it is staged first); before, such a step failed with a permission error.
- **Stopping or restarting audio no longer freezes an app for 15 seconds.** An app whose audio session was activated
  or deactivated a second time while its audio engine ran blocked its main thread for 15 s (a save-state step in an
  emulator, for example). The audio server reused the id of an IO context the app had just closed; ids are now never
  reused.
- **Glass:** the shadow under glass controls is Apple's blurred, offset shape (it was a grey box with a hard edge on
  light pages); native 3x pictures shade glass at 3x (sharp rims) and no longer miss a platter whose backdrop scale
  is a fraction; the keyboard's backdrop keeps the app's material (it was lighter and bluer than Apple's).
- **`frostline record DIR --native`** keeps every presented frame at the app's own scale (1206 x 2622 at 3x), with
  the same files as a normal recording, so `--video`, `--strip`, `--motion` and `--background`/`--stop` work with it.
- **`frostline screenshot PATH --native` works from your own account.** Through the installed command it returned the
  1x picture since 4.37.2; the service-account form in earlier notes is no longer needed.
- **Durations are app time everywhere, and you can say which clock you mean.** A plain number or `app:4s` is app
  time; `wall:64s` is time on the host (divided by the device's `--time-scale`). `swipe`, `pinch`, `hold`,
  `key --hold`, `wait-for`, `wait-stable`, `wait-home`, the `--wait` options, `record --seconds` and flow waits all
  follow it, limits are checked in app time, and every result echoes both (`time`). On a slowed device a long swipe
  no longer times out, and a flow written at normal speed no longer gives up early. `frostline help time` has the
  rules. Launch timeouts (`up`, `relaunch`, `down`) stay host seconds.
- **`frostline expect`, and `--expect-*` on actions, stop a drive at the step that did not happen.** `tap`,
  `double-tap`, `swipe`, `hold`, `key`, `type`, `tap-label`, `back` and `pinch` take `--expect-visible LABEL`,
  `--expect-gone LABEL`, `--expect-change`, `--expect-navigated`, `--expect-contains`, `--expect-timeout S` and
  `--step NAME`; `frostline expect --visible LABEL` (or `--gone LABEL`, `--change`, `--navigated`) checks after any other
  command. An unmet
  expectation is the error `expectation`, exit 16, with what is on screen instead and a screenshot and tree file in
  the run directory. The MCP server has the same tool (`expect`).
- **Waiting for a label costs the app less.** `wait-for`, `--wait` and the flow waits read the whole UI tree three to
  four times a second, on the app's main thread (13-14 % of it on a screen with 833 views). They now read it only
  after the display presented a new frame (or every 2 s), which brought that to under 3 %. `FROSTLINE_TREE_WAIT=0`
  restores the fixed-period reads.
- **`frostline motion stop DIR` and `record DIR --motion` hand the export over.** Through the installed command they
  ended with "could not copy ... motion.jsonl: Permission denied".
- **UI tests start apps that never came up under XCUITest.** A UI-test launch ran without the shared cache, so a
  large Swift app could spend over a minute in start-up scans while XCTest waited for its accessibility server ("has
  not loaded accessibility"); UI-test launches now use the shared cache like `frostline up`
  (`FROSTLINE_XCT_DYLD_CACHE=off` restores the old behaviour). And an app whose own start-up code loads a library could
  deadlock with Frostline's accessibility notice ("does not have a process ID"); the notice now waits until the
  app's start-up code has run.
- **On a team box, members get their own device names.** `--device auto` and the names a member may use stay inside
  the member's own devices (`bob`, `bob-2` ... `bob-16`); the shared names `d1`..`d16` are refused for members and
  remain for administrators and single-user boxes. Busy hints name one of your own devices.
- **Recording through `frostline mcp` lands in the caller's own folder on every box** (administrators and boxes
  without the users group included), and `fetch: true` returns the strip picture and the video. MCP tool texts say
  that paths are on the Frostline box, not on the machine the agent runs on.
- **Every command takes `--timeout`, and only commands that read standard input wait for it.** A command started
  from a script with an open standard input no longer hangs; a command that runs out of time ends with the error
  `timeout` and says what it was waiting for.
- **Error messages say why and what to run next** (no session, app gone, verify, permission, a home folder the service
  account cannot read).
- **`frostline help`:** `help VERB`, `help --all` (every command), `help --json` (the whole surface for an agent to
  read once), a suggestion for a mistyped command or option. `--minutes` on `frostline up` takes any whole number
  of minutes from 1 to 1440 (it was 10, 23 or 60).
- **The installer refuses a CPU that cannot run the kit, and says why.** The kit needs ARMv8.4 features (RCPC2, JSCVT:
  Neoverse N2/V1 and newer, Graviton3/4, Ampere AmpereOne, Azure Cobalt 100); on an older core (Neoverse N1:
  Graviton2, Ampere Altra) every launch died at once with an illegal instruction after a 14-minute install.
  `frostline doctor --host` and `frostline selftest` carry the same check.
- **This update rebuilds the runtime view and the shared cache once.** The launcher and several runtime parts
  changed. The update takes a few minutes, and launches until the new cache has landed run without it.

### Known at the 4.37.5 seal

- Settings > General > About stops Settings (also on 4.37.2 to 4.37.4).
- `frostline back` can report success when its edge swipe makes an app move on rather than go back (a game's title
  screen that starts on any touch).
- From "Known at the 4.37.2 seal", still open: a kit's shared cache can stay unbuilt after an update on a busy machine
  (`frostline setup` starts the build again), and `frostline relaunch --app Other.app` needs a device started with
  `--dev`.

## New in 4.37.4

- **`frostline back` succeeds only when the app navigated.** It used to report success when the screen's pixels
  changed, so a highlight, a scroll or a spinner passed as a navigation. It now needs a change in the UI tree: the back
  control or the navigation title changed, or the screen's labels did. Pixels that changed without a navigation give
  the new result `not-navigated` (exit 15, `screen_changed: true`); nothing changing at all is still `timeout`. The
  result carries `navigated`. `tap` and `swipe` report delivery only, as before: they never claimed an effect.
- **Recording through `frostline mcp` works for team members.** On a shared box a member's `record` was refused its
  output folder, or its files landed where the member could not read them. Recordings now go to the member's own
  stage folder (`/var/tmp/frostline-stage-UID/mcp/records`), readable and removable by the member. A folder outside
  the stage is refused with the forms that work: no folder, a bare name, or `frostline record` from your shell.
- **Your first `frostline add` no longer stops the installer's shared-cache build.** After a fresh install the cache is
  built in the background. A user's first launch stopped that build and every retry, so a new machine could have no
  shared cache half an hour later and every launch stayed uncached. The build now survives foreground launches, and a
  stopped build no longer uses up a try.
- **The first launch after a new shared cache lands is no longer slow.** It used to read the whole 3.26 GB cache again
  to check it (about 50 s on a fresh 4-CPU machine, once). The builder now saves its check results when it admits the
  cache. `FROSTLINE_SETUP_CACHE=now` in front of the installer or `frostline setup` builds the cache before setup
  returns (a longer install, cached launches from the start): meant for CI.
- **The runtime server no longer dies under iSH-like signal load.** Rarely (4 launches in about 1900 on one of our
  machines, all of one app) the server stopped with `ipc_mqueue_receive_results: strange wait_result` and took every
  app on the device with it. A wake-up that arrived after a signal had already resumed the call could resume a wait
  nothing had satisfied. Such a run is now left waiting. The runtime server is the only core file that changes.
  **Correction:** the 4.37.4 kit's copy of this page said the update builds no new shared cache. It does, once: the
  launcher change for the first-launch fix above gives the kit a new runtime view, and a new view means a new cache.
  The kit builds it by itself in the background (182 s on our 8-CPU machine, about 11 minutes on a 4-CPU machine
  that was launching apps meanwhile); launches until then run without the cache.
- **A run record keeps the device's service logs.** `frames-logs/` in the run directory holds what the device's
  services (notification service, permissions, plug-ins, keyboard) wrote, capped at 4 MB per file and 32 MB per run;
  they used to be deleted when the device went down. `FROSTLINE_FRAMELOGS=off` turns it off.

### Known at the 4.37.4 seal

- The other three items under "Known at the 4.37.2 seal" are unchanged: `frostline screenshot --native` works only as the
  service account, a kit's shared cache can stay unbuilt after an update on a busy machine (`frostline setup` starts
  the build again), and `frostline relaunch --app Other.app` needs a device started with `--dev`.

## New in 4.37.3

- **The blank first screen is fixed at its cause.** Up to 4.37.2 an app sometimes showed no first screen within 150 s
  although its process was alive (about 1 launch in 100, about 4 in 100 on one of our machines). The runtime server
  could let two "a message is waiting" notices go out ahead of the reply to a read. The reading side then took a notice
  for its reply and threw the real reply away, and that reply carried the app's request to the notification service: the
  app waited for an answer that was never going to come. The server now keeps its count of unsent notices right, and the
  reading side always waits for its own reply. On this release's runtime core the fix ran 528 launches in a row on the
  machine where the cause was found: no stall, and the dropped reply (it used to show in about 1 launch in 8) not once.
- **Nothing else changes.** 4.37.3 is 4.37.2 with a new runtime core (the runtime server and the system-call library).
  The commands, the tools and everything an app sees are those of 4.37.2.
- **The update is a core update:** see "Updates". The new core gives the kit a new shared cache, which `frostline
  update` builds in the background after the switch; launches meanwhile take 12-16 s.

### Known at the 4.37.3 seal

- The other three items under "Known at the 4.37.2 seal" are unchanged: `frostline screenshot --native` works only as the
  service account, a kit's shared cache can stay unbuilt after an update on a busy machine (`frostline setup` starts
  the build again), and `frostline relaunch --app Other.app` needs a device started with `--dev`.

## New in 4.37.2

- **An app can be given the iPhone's real 3x screen: `frostline up MyApp --scale 3`.** `UIScreen.main.scale` is then 3 and
  the screen 1206 x 2622 px, so the app loads its @3x images and lays out as on a phone. The presented screen,
  recordings, taps, `ui-tree` and plain screenshots stay in points at 1x. 3x is the default since 4.37.6, except for
  Flutter apps and games, which draw the whole screen themselves and are faster at 1x (`--scale 1` opts out). Launching
  an app at another scale than the device's last one costs one slow start (+5 s, then the first-touch record is current).
- **`frostline screenshot --native`** renders one screenshot at the scale the app sees: 1206 x 2622 px (the size a
  phone's own screenshot has) for an app started with `--scale 3`, Liquid Glass included. `--native --scale 3` gives
  that size for a 1x app too; its own images are then scaled up. It renders one extra frame; the screen you see is
  untouched. From 4.37.2 to 4.37.4 it works only as the service account: see "Known at the 4.37.2 seal".
- **Custom keyboards (keyboard extensions) type** into UIKit, SwiftUI and web fields. See "Works, with caveats" for how
  to turn one on.
- **Permission alerts look and sit where iOS 26 puts them** (wider platter, capsule buttons, the app-icon header), so a
  tap at the point where Apple's simulator shows "Allow" answers the alert here too. `ui-tree` gives the alert's frames.
- **A new device speaks en-US**, like a new simulator device on a Mac (it used to follow the Linux box's locale, which
  changed date pickers and number formats). `frostline up` and `test` take `--language fr-FR --locale fr_FR`; the choice
  stays with that app's device until you change it.
- **`ui-tree` lists more of what XCUITest lists:** links inside a combined SwiftUI list cell (a Toggle whose label holds a
  link) and a web page's landmarks (main, navigation, banner).
- **`tap-label` with a label under 3 characters matches only exactly,** so `tap-label H` taps the H key and never a
  "Search" field. `--contains` keeps the loose match.
- **`frostline test` runs UI tests built by Xcode 27.2** without editing the `.xctestrun`.
- **`frostline flow` works on a clean box:** the installer adds `python3-pil` and `python3-numpy`. Where they are
  missing, a flow stops before launching and names the `apt` line, and `frostline doctor --host` warns.
- **Rust and Bevy apps start.** The run-loop helper that keeps busy apps responsive now pairs every forced "about to
  wait" with a "woke up", which those apps' event loops require.
- **Two switches named in earlier notes now work on an installed kit:** `FROSTLINE_CHILD_ENV_FROSTLINE_RUNLOOP_FAIRNESS=0`
  (it made every launch fail from 4.36 to 4.37.1) and `FROSTLINE_RESERVE_ON_8=4` from your own account (it was dropped on
  the way to the service account; this one needs the 4.37.2 installer to have run, an update alone keeps the old rule).

### Known at the 4.37.2 seal

- **An app sometimes shows no first screen within 150 s** although its process is alive. `frostline down` and `up`
  again works. How often depends on the machine and the day: about 1 launch in 100 on two of our machines, about 4 in
  100 on a third on the day of this seal (4 of 102 launches on 4.37.1 there, and the same rate on 4.37.2). The cause is
  found: the runtime server can lose the reply to the notification service's first request, and the app waits for it
  forever. Fixed in 4.37.3.
- **`frostline screenshot --native` does not work from your own account.** The hand-over to the service account drops
  the option: you get the 1x image, and with the option before the path a file named `--native` appears in the current
  folder. Until it is fixed (it is not in 4.37.4) run it as the service account, into a folder that account can write:
  `sudo -u frostline /opt/frostline/bin/frostline screenshot --native /var/tmp/shot.png`.
- **A kit's shared cache can stay unbuilt after an update on a busy machine.** The cache for a new kit is built in the
  background. A build that is stopped twice (launches running the whole time) is not tried a third time, and apps
  then keep starting without the cache (Settings: about 20 s, not 12 s). `frostline setup` starts the build again.
- **`frostline relaunch --app Other.app`** (another app on the same device) needs a device that was started with
  `frostline up MyApp --dev`. After a plain `up` it is refused at once and says so; a plain `frostline relaunch`
  works on every session.

## New in 4.37.1

- **Swipes and drags are smooth at any length.** A long `frostline swipe` or drag used to move in coarse steps (a 5 s
  scroll moved 24 times a second); it now moves at the display's rate, and a swipe may last up to 60 s. Swipes of a second
  or less are exactly as before.
- **Game controllers and keyboard shortcuts reach apps that check for keyboard focus** (an emulator's pause menu, for
  example): the app in front now has it, as on a device. `FROSTLINE_CHILD_ENV_FROSTLINE_SCENE_KEYBOARD_FOCUS=0` turns it off.
- **One app at a time gets more of an 8-CPU machine:** 6 of its CPUs instead of 4 (typing and launches are quicker).
  `FROSTLINE_RESERVE_ON_8=4` gives the old split back (from your own account as of 4.37.2).
- **Going back with `frostline update --rollback` keeps that kit's shared cache**, also on a machine that has installed
  several kits, so the first launch after a rollback is not slow.
- **SceneKit characters with GPU skinning draw on the Metal layer** (the Fox 2 sample's character, its lit rocks, embers and
  haze), and more of SceneKit's and MapKit's own shaders translate.
- **Maps draw when the shared cache is off** (`FROSTLINE_DYLD_CACHE=off`, as on CI machines).
- **Flows wait for the button, not its label.** `extendedWaitUntil {text: ..., enabled: true}` could pass on a button's
  text while the button was still disabled, and the next tap was ignored (one React Native app's purchase flows: 2 ignored
  taps in 36 runs on 4.37, 0 in 24 now). A tap also waits while the screen is still changing, up to about 2 s.
- **`frostline record` from your own account saves its recording again.** In 4.36 and 4.37, `record ... --stop` (and a
  flow's recording step) ended with "output copy incomplete" and no video unless it ran as the service user.
- **`--variant nohostedtree` works on an installed kit** (it turns off listing other processes' sheets in `ui-tree`); the
  4.37 kit refused it with "no prebuilt entry".
- **The installer's time-left line is steadier**, and each stage says what it is doing.
- **Docs:** run the installer as `sudo bash ./install-canon4.NN.sh --yes`, and `frostline update` without `sudo`.

## New in 4.37

- **Faster thread locking inside apps, opt-in.** Locks and condition variables that only one app uses can be handled
  inside the app instead of by the runtime's background server. Games gain the most (our Bevy sample presents about 21
  frames a second with it against about 13 without, counted at the graphics layer's own present call: about 1.65 times).
  It is off by default in 4.37: with it on, a device's background processes can outlive a
  relaunch and keep a CPU busy until `frostline down`, which makes the next relaunches slow (seen in 2 of 7 relaunch
  sessions). Turn it on for a device with `FROSTLINE_CHILD_ENV_DARLING_PSYNCH_INPROC=1 frostline up ...`; if relaunches
  get slow, `frostline down` and `up` again.
- **SceneKit and SpriteKit on the Metal layer:** SceneKit's own run-time shaders compile, and SpriteKit draws through the
  layer, so SceneKit scenes with a SpriteKit overlay show both.
- **`frostline exec` has a time limit:** 30 minutes by default (`--timeout S` or `FROSTLINE_EXEC_TIMEOUT=S`; `0` = none),
  and `frostline down` now ends a device whose `exec` is stuck instead of waiting behind it.
- **`frostline record --background` keeps recording across a relaunch** of the app (it stopped getting frames before).
- **`frostline doctor --bundle`** writes one archive to send us: the host check, the last launch's report and scrubbed logs.
- **`frostline update` says what to do** when it is run with `sudo` or when a developer tree blocks it.
- **Writing movie files** (AVAssetWriter and export sessions) no longer fails with "function not implemented".
- **SceneKit ambient occlusion on the Metal layer:** SceneKit's SSAO kernels now compile and run (they used to stop the
  frame from ever finishing).
- **`ui-tree` and taps follow Apple's "hittable" (4.37.1):** what a form or page sheet covers stays in the tree, as on
  Apple's simulator (measured with XCUITest on Xcode 27.2, iOS 26.5), and is marked `"hit": false` with `hit_by`, the
  element that would receive a touch there. `tap --label`, `find` and flow `tapOn` prefer elements that are not covered,
  so a control under a sheet no longer wins over the sheet's own control with the same name. `frostline ui-tree --hit`
  marks every element. When every match is covered, `tap --label` waits up to 2 s, then taps and reports `occluded_tap`
  (`--strict-hit` refuses instead, as XCUITest does). The 4.37 opt-in `FROSTLINE_TREE_MODAL` is gone.
- **For tools that drive the CLI (behaviour since 4.36):** a plain `frostline up` while only a tool device is up (the one
  `frostline exec` starts) puts the app on a free device, usually `d1`, not in the default session. The result of `up`
  says so (`"device": "d1"`, `"moved": ...`). Later commands without `--device` still look at the default session:
  `screenshot` answers "no app is running" and a second plain `up` is refused as busy. Read `device` from the result of
  `up` and pass `--device` (or set `FROSTLINE_DEVICE`) on every later command.
- **The runtime server guards its own limits better:** it counts the file descriptors each app makes it hold, refuses
  past a budget instead of running out, and survives a failing request.

### Known at the 4.37.1 seal

- **Delta's save state:** the Save State screen now opens, but the app then stops answering for about 15 s and the
  screen's + button is not in the UI tree, so a save state cannot be made by label yet. Games start and play.

## Fixed in 4.36.1

- **Picking a file from "On My iPhone" could take the whole device down a few seconds later** (the app then never came back
  from `frostline relaunch`; 4 of 6 tries on 4.35.3 and 5 of 6 on 4.36 in KeePassium). The runtime server crashed when the
  search service released a missing object. Fixed in the server; with it the picker's Recents tab also loads its index.
- **Flows:** labels that end in an inline image match the text as written on iOS; `tapOn` retries once when nothing changed
  (Maestro's default `retryTapIfNoChange`); a blinking text cursor no longer keeps a step waiting; `enabled:` selectors see
  disabled buttons (`disabled` in `frostline ui-tree`).
- **An app that deletes its own temporary folder at launch** (DuckDuckGo does) no longer stops the permission service.
- **`FROSTLINE_DYLD_CACHE=off`** now really runs without the shared cache (it still carried and pruned it before).

## New in 4.36

- **Shared boxes (`install --team`):** each member gets their own default device, apps and outputs; commands on someone
  else's device are refused with who holds it; `frostline up` stops at once with `error: full` when the box is full.
- **Flows:** `frostline flow` runs Maestro YAML as written (nested `runFlow`, `launchApp` from a cold start, relative
  selectors such as `below:` and `rightOf:`, `startRecording`/`stopRecording`) and waits for the screen to settle by
  pixels before each step.
- **Recording:** a background recording belongs to the session that started it, a second recording into the same folder is
  refused, and `frostline down` checks its own cleanup and says what it kept (caches) and what it could not remove.
- **`frostline motion`** (per-element motion timelines and frame strips from a recording), and more of the CLI over MCP.
- **Permission prompts:** apps that declare microphone or motion use get the system's real permission prompt
  (`--variant notccprompt` turns the automatic part off).
- **UI tests of Metal and Flutter apps** draw: the app under test now gets the Metal layer, as it does when launched
  normally (`FROSTLINE_UITEST_INDIUM=0` turns it off).
- **Keyboard:** the keyboard service is warmed after the first screen, and the main run loop reaches its idle work while
  the app is busy, so the first keyboard appears sooner (`--variant nopwkbd` turns the warm-up off; so does
  `--profile lean`, below).
- **Shaders:** more Metal shader forms translate (resource handles passed by value, depth comparison forms, constant
  samplers).

## Fixed in 4.36

- **The shared cache could fail to build on machines with many system images** ("no read-only padding large enough for
  the path trie"), and every launch then ran without it (slower starts). The cache file now grows to hold the table.
- **A shared-memory address reused by the audio service could stop an app** (an assertion in Apple's audio library); the
  runtime server now retires the stale record (`FROSTLINE_CHILD_ENV_DARLINGSERVER_D190_STALE_RETIRE=0` turns it off).
- **Root helpers, second round** (review #5 follow-ups, #458): the stall snapshot re-checks the member's identity after each
  read as root, the signal helper re-checks before every signal and sends it with the service user's credentials only, stale
  partial files are cleaned, and the installer refuses state parents that are not root-only (above).

## Fixed in 4.35.3

- **The runtime's background server could run out of file descriptors under load**, and the app then stopped inside
  Apple's XPC library ("BUG IN CLIENT OF LIBXPC"; our probe app, which exercises about a hundred system frameworks, stopped
  that way in 6 of 10 runs on 4.35.2 on our busiest test machine, mostly right after its MapKit checks). The server holds one
  connection per app and system-service thread, about 1,000 at that point, and was limited to 1,024. It now starts with a
  limit of 65,536 (apps and system services keep theirs): 0 of 10 runs on 4.35.3 on the same machine, with the server
  peaking at 995-1,084.
  `FROSTLINE_CHILD_ENV_DARLINGSERVER_NOFILE=0` keeps the old limit (for a comparison), `=N` sets another.

## Fixed in 4.35.2

- **Security: the `frostline` service user could escalate to root through its helpers** (the stall snapshot, signal trace,
  mount and teardown helpers its sudo rule lets it run; all alpha kits up to 4.35.1, single-user installs included). The
  helpers now check every argument, write and mount through descriptors that refuse symlinks, and the installer writes its
  sudo rules through a private temporary file. Update to 4.35.2.

## Fixed in 4.35.1

- **`frostline doctor` no longer fails with "no gcc"** on a fresh machine. Launches never needed it (the kit carries the
  small DNS-SD daemon prebuilt); the installer now also adds build-essential after the install for the fallback build.
- **`frostline --version`** reports the release number as `version` (`4.35.1`); the kit's format number is `format`.
- **Several people on one box:** `FROSTLINE_DEVICE=NAME` now works for everyone, not only the service user (the installer
  keeps it, and the client passes it on as `--device`). A plain `frostline up` still takes the default session, which uses
  the whole host: while it runs, no device can start. On a shared box, everyone (the admin too) uses their own device.
- **`screenshot PATH`, `record DIR`, `report` and `audio --out` with `--device`** (before or after the command) write the
  file as you; `--device` before the command used to make the service user try to write into your home.

## Fixed in 4.35

- **Picking files from "On My iPhone"** works (KeePassium, Pocket Casts): the picker's tab bar (Recents / Shared / Browse)
  now draws. The Recents tab can show "Content Unavailable" the first time; tap Browse (On My iPhone works) or Try Again.
- **Pocket Casts plays a downloaded file**, and **reading media samples with AVAssetReader** works (both stopped the app
  on 4.34).
- **Go apps** (for example Outline, the VPN client) reach their first screen.
- **Bevy (Rust game engine) apps** no longer crash on their first frame, and **RetroArch** draws its main menu.
- **Saber (Flutter)** draws (it showed a blank screen on 4.34).
- **Rotation:** `frostline rotate landscape-left` (and `XCUIDevice.shared.orientation` in UI tests) turns the device; apps
  that support the orientation rotate.
- **A tap outside an open menu** only dismisses the menu, as on iOS (it used to reach the control underneath).
- **System pickers and browsers in your app's ui-tree** are on by default: `frostline ui-tree` lists what a system sheet
  shows inside your app and hides it while your app covers it; taps on those labels work. `--variant nohostedtree` turns it off.
- **`--clear-state`** now also resets app-group containers, preferences, cookies and caches, and works on `relaunch` and
  `test`. It removes the app's keychain items too; `--keep-keychain` keeps them (as a Mac simulator reinstall does).
- **`report` and `record`** write into your home folder (or `--out DIR`) as your own files.
- **`frostline --version`** names the release.

## Does not work yet

- **Maps show a grid, not a map.** Apple's map tiles do not load, with or without internet: MapKit draws its placeholder
  grid, with the scale bar, the Apple Maps logo and your location dot on top. Map overlays an app draws itself do draw.
- **React Native Skia apps on Skia's Graphite renderer draw blank canvases** (the React Native Skia example's Breathe and
  Hue screens: header only; "failed to get the MTLFunction 'dawn_entry_point'" in `frostline logs --native`). Apps on
  Skia's Ganesh Metal renderer (most React Native Skia apps today) draw.
- **Bevy's 3D scenes do not draw yet:** the app runs and its UI draws, but the lit scene needs shader features the Metal
  layer does not have yet.
- **Some sign-up and server steps:** openHAB's and ownCloud's server setup, Delta's save state, Clipbara's rename and the
  SwiftUI-Games menu do not complete in our tests.

## Works, with caveats

- **The device-address guard after a full firewall flush:** the guard that keeps every device-side forward address
  forward-only is re-asserted from nftables' own events within 50-64 ms (MEASURED; a `nft flush ruleset` needs root or
  another firewall tool - members cannot cause one), and the 15 s timer is its backstop; a connection landing in that
  window reaches an unmarked listener. The follow-up that removes the window entirely is a per-member cgroup
  bind/connect hook.

- **UI tests of apps that show web pages** (WKWebView) work: Wikipedia's 84-test UI suite passed 81, skipped 2 and failed 1.
  A UI-test session stops after 60 minutes, so run long suites in parts: `frostline test DIR --max-tests-per-session 7`.
- **Wikipedia's home tab sometimes waits about a minute in UI tests.** That is the app's own refresh spinner never
  stopping (a bug in the app, not in Frostline).
- **Custom keyboards (keyboard extensions)** type into UIKit, SwiftUI and web fields (15/15 with a test keyboard,
  5/5 with Scribe, across relaunches). Settings › General › Keyboard does not open yet, so enable a keyboard with two
  preferences, then relaunch the app you type into:
  `frostline exec /usr/bin/defaults write -g AppleKeyboards -array "en_US@sw=QWERTY;hw=Automatic" <your.keyboard.bundle.id>`
  and `frostline exec /usr/bin/defaults write -g AppleKeyboardsExpanded -bool YES` (without the second, UIKit ignores the
  list and shows only the system keyboard). Switch with the globe key (`tap-label "Next keyboard"`); the keyboard's keys are
  in `ui-tree` with `process` set to the extension, at their screen positions. `frostline type` types through the system keyboard.
- **Web pages in apps (WKWebView)** load over HTTPS and render text in every script we tried, with images and scrolling.
- **.NET apps (MAUI, Mono)** reach their first screen.
- **Apps that link MapKit, Metal or RealityKit draw through the software Metal layer by default.** `--variant
  noindiummetal` turns it off for an app.
- **A device left up for many hours slowly grows.** The runtime's background server keeps one small memory object per
  minute that it never releases (I: the status bar clock's redraw; about 60 an hour, about 15 MB an hour, measured on 4.35.2
  over 40 minutes). Sessions end after 23 minutes by default and are not affected; take a device you keep up for hours down
  and up again now and then. A fix is in progress.
- **Typing under heavy load** (four devices at once) can still need a retry; one app at a time is reliable.
- **How many devices a box takes** (light apps such as Settings): an 8-CPU, 32 GB box runs up to 5 at once (measured: all
  ready in 12-26 s); from the 4th each device has 2 CPUs, so swipes are less smooth. The limit is 5 devices per 8 CPUs
  (inferred for other sizes: 2 on 4 CPUs, 10 on 16), and a new device needs 2.5 GB of free memory. When the box is full,
  `frostline up` stops at once with `error: full`, lists who holds each device and how to free one (set
  `FROSTLINE_MAX_DEVICES` to change the limit). More RAM helps only heavy apps (WebKit, games) and many record or test jobs.
- **Very large 3D scenes** run at the speed of the CPU renderer; OpenGL ES games like ClassiCube show 54-58 frames a second at
  the display's compositor, which is how often the screen is redrawn, not yet the game's own frame rate (being re-measured).
- **FUSE's `user_allow_other`:** keep it off in `/etc/fuse.conf` (the default). With it on, a FUSE mount inside a launch
  folder can make `frostline snapshot` and the runtime image helper wait forever. The installer warns when it is on.
- **Shared boxes (`install --team`, 4.36):** `frostline up` as root or as the service user itself (not through your own
  account) still takes the solo session, which holds the whole box: members' launches wait 30 s and fail `busy` until it
  ends. From your own account, admins included, `up` goes to your own device; `--solo` is not accepted.
  Devices started before the upgrade belong to the admins until they end.
- **If the simulator's server process dies, the session holds its device until you run `frostline down`.** The app and
  its screen are gone; `frostline status` and `run show` say `ended` with the reason `server-died`. Run `frostline
  down` and start again. (On 4.37.7 they said `app-exited` and nothing named the server. Fixed in 4.37.7.1.)
- **Sessions longer than 60 minutes did not start on 4.37.7 and earlier.** Fixed in 4.37.7.1: every length from 1 minute
  to 24 hours starts.
- **The guard is not a hardened sandbox.** 4.37.7.1 closes the way out that 4.37.7 listed here (app or `frostline exec`
  code reaching background services of the account that runs the simulator). We still do not call the guard a security
  boundary against an app that is trying to break out: use a shared box only with people and apps you trust.
- **Team members are trusted.** Team mode keeps members from tripping over each other (own devices, own apps, refusals
  on others' devices), but any member's app or tool code can read shared state and can take over other members' devices.
  Only add people you'd give admin access to the box. Why (measured on a shared box): every member's apps and `exec`/`test`
  tools run as the one service user, so their code can read the whole Frostline state through the device's view of the
  host (`/Volumes/SystemRoot`): other members' device records, saved app data, logs and staged files. It can also signal
  (stop) other members' device processes, and anything it can read it can use. Landlock limits where a tool writes, and
  the CLI refuses commands on other members' devices, but neither is a boundary against a member's own code. Real per-
  member isolation is planned before Frostline is offered to people who do not trust each other.
- **Page merging (KSM) is for single-owner boxes only (4.37.12+).** `install.sh --single-owner` starts the kernel's
  same-page merging and lets each device's processes join it. Identical memory pages of different devices are then kept
  once (MEASURED: about twice as many idle devices fit in the same memory). A merged page is copy-on-write, so writing to
  it takes a page fault, and that fault's timing tells the writing code whether another device held the same bytes: a
  side channel between devices. That is why it is never on by default and never on a team box: `--team` refuses
  `--single-owner`, an upgrade of a team box turns it off, and on a team box no launch marks its devices, whatever a
  member passes (`--variant ksm`, `FROSTLINE_CHILD_ENV_FROSTLINE_KSM=on` and a running ksmd change nothing there). Only an admin can opt a team
  box in: `sudo python3 -B /opt/frostline/stack/tools/frostline_ksm.py team-allow --accept-side-channel` (root writes
  `/etc/frostline/ksm-team`; `team-deny` withdraws it and lists the devices still marked, which `frostline down` and `up`
  clear). `--variant noksm` (or `FROSTLINE_CHILD_ENV_FROSTLINE_KSM=off`, the form that crosses sudo) keeps one device out on any box. `frostline_ksm.py disable
  --no-persist` stops the scanning for the box and leaves the pages already merged merged; `disable --unmerge` gives the
  memory back and refuses when the host lacks the room. Needs Linux 6.10+ (the installer already needs 6.11+). KSM itself is
  host-wide: it does not stop another program on the box from registering its own memory.
- **What team mode does guard (4.36):** paths a member names are used only inside their own stage (`/var/tmp/frostline-
  stage-UID/`, which the `frostline` command fills and empties as you): output options (`exec --report/--diag`, `test
  --junit`, `record DIR`, `audio --out`, `report --out`, `flow --output`, `strip --out`, `motion --plot`, `screenshot
  PATH`) and input files (flows, `--redact`, `multitouch`) go through the command, never into the service user's own
  files. `report`/`doctor --run` take only your own runs; `up --secrets` and `push-file` read the file as you. Owner-
  only files (mode 600) and your home are never staged on a team box (chmod g+r a file a tool needs); a /var/tmp without
  POSIX ACLs refuses to stage. Input paths (`add`, `up`/`relaunch --app`, `test`, `trust add-root`, `exec PROGRAM`, a
  `.app` given to `push-file`/`data clear`) must be in your stage or readable by you; one outside your stage may
  not hold links that lead outside it (copy the target in). `FROSTLINE_CHILD_ENV_*` and
  `FROSTLINE_UITEST_*` take short switch values only (paths are dropped).  The service user's root helpers were hardened in 4.35.2: arguments are checked, mounts and writes use descriptors, and state folders never follow links. On 4.35.2 and later, member code is not known to reach root through them. Older kits should update to 4.35.2. Input paths a member names
  directly through sudo are checked when they are named; a member who swaps their own files during the call can still
  point the service user elsewhere (the `frostline` command stages inputs as you and is not affected).
- **Every member can watch every device** (screen, ui-tree, screenshots): looking is shared by
  design. Saved app data moved to per-account folders in 4.36: data saved before the upgrade under a device name stays
  where it was; an admin removes it with `frostline data clear` (or leaves it).

## Mac-only or hardware

- Element X's logout crashes on the real Mac simulator too.
- Camera apps have no camera.

## Rare

- Our probe app's media-decoding check (AVAssetReader) stopped the app in 1 of 10 runs on both 4.35.2 and 4.35.3 (a
  different fault from the one fixed in 4.35.3). If an app of yours stops while reading media, send us `frostline report`.
- An app very occasionally ends with a runtime fault when its background server connection drops; this release makes
  the background server survive more of those cases. Report any you see.

## Disk

- Each kit keeps its own runtime views (about 0.5 GB). Setup, `update` and the daily cleanup keep the current kit's, the
  last two kits' and the one the next update reuses, and remove the rest, plus any interrupted shared-cache build.

## When something goes wrong

- **A launch failed:** `frostline doctor` explains it; the app's own errors come first.
- **An app is blank or stuck:** `frostline ui-tree` (is anything on screen?), `frostline screenshot`,
  `frostline logs --native --tail 40`.
- **Fresh app state:** `frostline up MyApp --clear-state`, or `frostline data clear MyApp`.
- **Send us a bug:** `frostline report` writes one scrubbed `.tar.gz` into the current directory (or `--out DIR`) as your
  file; it never uploads anything, and you send it.
- **Tests need a Mac once:** `frostline test` needs Xcode 26.6 or later copied from a Mac
  (`frostline setup --derive --xctest-platform /path/to/Xcode.app`); `frostline test DIR --list` works without it.
- **Sessions end after 23 minutes** by default (`frostline up MyApp --minutes 60` for longer; `frostline status` shows
  `remaining_s`).
