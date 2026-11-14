# Frostline alpha: known issues

For the private alpha, release 4.35.3 (4.35 plus install, shared-box, security and runtime fixes; the numbers are 4.35's unless
marked 4.35.1 or 4.35.3). Every number was measured on this release unless it says otherwise. "Fresh machine" means a new 4-CPU,
16 GB Azure Arm VM (Standard_D4ps_v6, Ubuntu 24.04, standard SSD) set up exactly as the quickstart says.

## Timings you can expect

- **Install:** about 10 minutes (596 and 598 s on our last two fresh machines). Most of it is downloading and unpacking Apple's simulator runtime and checking it; a slower
  download or disk makes it longer. The shader compiler (clang-19, llvm-19), ffmpeg and a C compiler (build-essential)
  install after that, in the background, for a minute or two; `frostline selftest` warns until they are in.
- **First app after install:** about 14 s (13.6 s for an app that does not wait on the internet, 13.9 s for one that does; 11.4-15.7 s across
  eight fresh-machine runs during this release). The shared cache builds in the background for about 10-15 minutes after
  install; launches meanwhile take 12-16 s.
- **Later launches:** 10-12.5 s cold (after the page cache is dropped); 7-10 s warm.
- **UI tests (XCUITest):** the first test of a session about 2 minutes, each later run about 35 s.

## Updates

- **`frostline update` from 4.34 to 4.35** changes the runtime core, so the first time takes about 2.5 minutes (155 s measured): it launches
  Settings once to build the new runtime view and LaunchServices' store. Your first app is then ready in about
  18 s, and later apps start in 12-16 s while the shared cache rebuilds in the background (about 12 minutes).
- **Updating to a kit this machine has set up before** (for example after a rollback) takes about 20 s, and apps start at
  their normal speed.
- **`--rollback`** takes 16-22 s; the previous kit's apps start from its cache (about 10 s).
- An update to the kit you already run says so and changes nothing. A kit older than the alpha (4.33 and before) is
  refused as an update target.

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

- **Shared boxes: members must be trusted like admins.** The sudo rule that lets a member run `frostline` gives them the
  whole CLI as the `frostline` service user (its apps, data and devices, everyone's). Everyone's apps and devices share one
  namespace, and any member can stop any device. Give each person their own device (`--device NAME` or
  `FROSTLINE_DEVICE`). Per-person devices and ownership are planned.
- **UI tests of apps that show web pages** (WKWebView) work: Wikipedia's 84-test UI suite passed 81, skipped 2 and failed 1.
  A UI-test session stops after 60 minutes, so run long suites in parts: `frostline test DIR --max-tests-per-session 7`.
- **Wikipedia's home tab sometimes waits about a minute in UI tests.** That is the app's own refresh spinner never
  stopping (a bug in the app, not in Frostline).
- **Web pages in apps (WKWebView)** load over HTTPS and render text in every script we tried, with images and scrolling.
- **.NET apps (MAUI, Mono)** reach their first screen.
- **Apps that link MapKit, Metal or RealityKit draw through the software Metal layer by default.** `--variant
  noindiummetal` turns it off for an app.
- **A device left up for many hours slowly grows.** The runtime's background server keeps one small memory object per
  minute that it never releases (I: the status bar clock's redraw; about 60 an hour, about 15 MB an hour, measured on 4.35.2
  over 40 minutes). Sessions end after 23 minutes by default and are not affected; take a device you keep up for hours down
  and up again now and then. A fix is in progress.
- **Typing under heavy load** (four devices at once) can still need a retry; one app at a time is reliable.
- **Very large 3D scenes** run at the speed of the CPU renderer; OpenGL ES games like ClassiCube run at 54-58 fps.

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
