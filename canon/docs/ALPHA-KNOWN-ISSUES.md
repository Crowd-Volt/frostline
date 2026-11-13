# Frostline alpha: known issues

For the private alpha (release candidate 4.34). Every number was measured on this release unless it says "expected".
"Fresh machine" means a new 4-CPU, 16 GB Azure Arm VM (Standard_D4ps_v6, Ubuntu 24.04, standard SSD) set up exactly as
the quickstart says.

## Timings you can expect

- **Install:** about 10 minutes (569-635 s on twelve fresh machines, half of them under 600 s). Most of it is downloading
  and unpacking Apple's simulator runtime and checking it; a slower download or disk makes it longer.
- **First app after install:** 12.3-14.2 s for an app that does not wait on the internet (NetNewsWire), 12.0-16.1 s for
  one that does (Ice Cubes). The shared cache builds in the background for about 10 minutes after install; launches
  meanwhile take 12-16 s.
- **Later launches:** 10-12 s cold (after the page cache is dropped) on most machines (10.4-11.8 s on the last four), 13-15 s
  on two that were slower at everything; 8-10 s warm.
- **UI tests (XCUITest):** the first test of a session about 2 minutes, each later run about 35 s.

## Updates

- **`frostline update` to a new kit** takes about 2-2.5 minutes the first time that kit is set up on your machine
  (131-143 s measured): it launches Settings once to build the new runtime view and LaunchServices' store. Your first app
  is then ready in about 15 s and later apps start in 12-16 s while the shared cache rebuilds in the background
  (about 12 minutes), then in 8-12 s.
- **Updating to a kit this machine has set up before** (for example after a rollback) takes 4-20 s, and apps start at
  their normal speed.
- **`--rollback`** takes 2-26 s; the previous kit's apps start from its cache (8-16 s).
- A box installed with an older test kit has no `update` command yet: run the new kit's installer once
  (`sudo ./install.sh --yes --kit KIT.tar`).

## Does not work yet

- **Maps show a grid, not a map.** Apple's map tiles do not load, with or without internet: MapKit draws its placeholder
  grid, with the scale bar, the Apple Maps logo and your location dot on top. Map overlays an app draws itself (its own
  tiles from a local server or its bundle) do draw.
- **A MapKit app can crash.** Apps that link MapKit now draw through the software Metal layer. After about a minute of
  panning and zooming, Open GPX Tracker stopped with "VectorKit received null texture from Metal" (2 of 2 runs in one test
  round; it did not stop in a later one). Our MapKit probe app also sometimes stops right after its map view closes, inside
  Apple's XPC library (5 of 18 runs on one machine, 0 of 11 on fresh machines). `--variant noindiummetal` turns the Metal
  layer off for an app (its maps then draw one flat colour).
- **Reading media samples with AVAssetReader stops the app** (our probe app, 10 of 10 runs). Playing audio and video works.
- **Bevy (Rust game engine) apps crash after their first frame.** Five of the fifteen shaders the example compiles at
  run time are refused, and the app then stops.
- **Picking files from "On My iPhone"** does not work in some apps (KeePassium, Pocket Casts).
- **Some sign-up and server steps:** openHAB's and ownCloud's server setup, Delta's save state, Clipbara's rename and the
  SwiftUI-Games menu do not complete in our tests.

## Works, with caveats

- **UI tests of apps that show web pages** (WKWebView) now work: Wikipedia's 84-test UI suite passed 81, skipped 2 and
  failed 1 on a build with this release's UI-test changes. A UI-test session stops after 60 minutes, so run long suites in
  parts (Wikipedia's article tests in sessions of 7 tests or fewer).
- **Wikipedia's home tab sometimes waits about a minute in UI tests.** That is the app's own refresh spinner never
  stopping (a bug in the app, not in Frostline).
- **System pickers and browsers in your app's ui-tree are opt-in.** With `--variant hostedtree`, `frostline ui-tree` lists
  what a system sheet shows inside your app (the document browser, pickers) and hides it while your app covers it (an
  alert on top); taps on those labels work. It is off by default in this release while we check whether it slows tree reads
  when several devices run at once. UI tests turn it on by themselves.
- **Web pages in apps (WKWebView)** load over HTTPS and render text in every script we tried, with images and scrolling
  (example.com and en.wikipedia.org in Firefox).
- **.NET apps (MAUI, Mono)** now reach their first screen (a MAUI dashboard and the eShop login).
- **Rocket.Chat** now reaches its first screen ("Add workspace").
- **React Native Skia** apps draw their canvases (the example's Breathe, Hue and Digital Rain screens).
- **Apps that link MapKit or Metal draw through the software Metal layer by default.** `--variant noindiummetal` turns it
  off for an app.
- **Typing under heavy load** (four devices at once) can still need a retry; one app at a time is reliable.
- **Very large 3D scenes** run at the speed of the CPU renderer; OpenGL ES games like ClassiCube run at 46-59 fps.

## Mac-only or hardware

- Element X's logout crashes on the real Mac simulator too.
- Camera apps have no camera.

## Rare

- An app very occasionally ends with a runtime fault when its background server connection drops. This release fixes
  the most common cause (a dropped connection used to stop the background server); report any you see.

## Disk

- Each kit keeps its own runtime views (about 0.5 GB). Setup and `update` now keep the current kit's, the last two
  kits' and the one the next update reuses, and remove the rest.

## When something goes wrong

- **A launch failed:** `frostline doctor` explains it (its top frames are the crash report).
- **An app is blank or stuck:** `frostline ui-tree` (is anything on screen?), `frostline screenshot`,
  `frostline logs --native --tail 40`.
- **Fresh app state:** `frostline up MyApp --clear-state`, or `frostline data --erase MyApp`.
- **Send us a bug:** `frostline report` writes one scrubbed `.tar.gz`; it never uploads anything, and you send it.
