# What works

Which apps run, what is missing, and how close the screens come to Apple's Simulator on a Mac. Speed and density
numbers are on [numbers.md](numbers.md). The current list of known problems: [known issues](../canon/docs/ALPHA-KNOWN-ISSUES.md).

## What it does not do

Frostline is not Apple's Simulator, and it does not replace a Mac. You still need Xcode, on a Mac or a macOS CI runner, to build your app and to ship it to the App Store. App Store downloads are encrypted and do not run. It has one runtime, iOS 26.5. It does not look or behave exactly like Apple's Simulator: on kit 4.38.34 (2026-12-09), 445 of 593 scripted steps (75.0%) across 78 open-source apps matched a Mac in both of two runs. SwiftUI, UIKit and React Native are the focus. Flutter support is a work in progress. 3D, Metal, games and maps are partial, everything is drawn on the CPU, there is no camera, and some apps crash. It is not a sandbox for code you do not trust: run it on a box that holds no secrets. Read [the known issues](../canon/docs/ALPHA-KNOWN-ISSUES.md) first.

## App kinds

Focus on SwiftUI, UIKit and React Native/Expo for everyday UI tests. Most web and hybrid apps also work.
**Flutter support is a work in progress.** Kotlin Multiplatform, .NET, 3D, Metal, games and maps have partial
coverage. The camera has no feed yet.

The figures in this table are from older kits (alpha-4.38.32 board, 2026-12-07; React Native corpus on alpha-4.38.33). They have not been re-measured on the launch kit: TODO(bench). "Respond" means the app launches and responds to input in both of two launch-ladder runs. "Match" means at least 80% of an app's scripted steps match Apple's simulator on a Mac.

| App kind | Status | Measured | Known gaps |
|---|---|---|---|
| React Native / Expo | works | Board apps: 6 of 6 respond, 5 of 6 match, 89.6% of steps match. A separate corpus of 10 open-source apps (alpha-4.38.33): 10 of 10 reach the right first screen in 8.5 to 12.7 s, 7 of 10 pass their core flow in both runs with no app-side failure, and none crashed in 26 runs | Rocket.Chat (3 runs) crashed during or after board tests (alpha-4.38.32, not re-measured since). The React Native Skia example's exit crash is gone on the alpha-4.38.34 board (2 runs). Maps untested. 4 of the 10 corpus apps were built on Linux; the others were built on a Mac |
| SwiftUI | works | 21 of 21 respond, 14 of 21 match, 81.2% of steps match | The misses include MapKit, material (blur) effects, layout, and live data or failures on the Mac side of the comparison |
| UIKit | works | 11 of 11 respond, 8 of 11 match, 85.1% of steps match | Text metrics (Runestone), landscape (Moonlight), capture timing |
| Flutter | **Work in progress** | 9 of 9 respond, 4 of 9 match, 57.3% of steps match | Most misses look like live data that differs from the Mac reference (inferred, not proven): Hacki, Thunder, Saber. Immich and AppFlowy are capture timing. 5 Flutter app runs crashed during or after the test |
| Web and hybrid (Capacitor, Ionic, Tauri, Toga) | works | 7 of 7 respond, 5 of 7 match, 91.1% of steps match | WebGL is off until an app first asks for it |
| Kotlin Multiplatform, .NET | partial | KMP/Compose: 7 of 7 tested respond, 3 of 8 match. .NET: 2 of 3 respond, 2 of 3 match | Avalonia is not running 10 s after launch. Most KMP misses are live data (inferred). 4 KMP app runs crashed during or after the test |
| 3D, Metal, games (SceneKit, RealityKit, SpriteKit, Bevy, emulators) | partial | 9 of 12 respond | Metal is drawn in software on the CPU. An app that links only SceneKit falls back to OpenGL and draws wrongly. RealityKit models are missing (VRMKit). Glide's UI tests never start (the accessibility handshake). Some Bevy scenes and a LÖVE game do not draw; RetroArch draws at the wrong scale. Video in a Metal scene can stall at 3x |
| Maps (MapKit) | partial | Map captures that still showed the loading grid (3 map apps, 5 passes each): 18 of 40 before the fix now in alpha-4.38.33, 1 of 40 with it | No React Native maps app tested |
| Camera | not yet | Camera and microphone permission prompts work (1 app) | No camera feed |

On the alpha-4.38.32 board (older kit), an app crashed during or after its test in 21 of 161 app runs (8 of them after every step had
passed). This happened across Flutter, Kotlin Multiplatform, React Native, SwiftUI, game and two other apps, and two crash signatures
account for 16 of the 21. Fixes for 16 of them are merged. TODO(bench): count on the launch kit.

These are the step board (two runs each, with a third run where the first two differed) and the corpus. Some apps are compared by first screen only and are
counted in the launch ladder below. Fixes that are built but not released are not counted here.


## Parity with a Mac

| Measure | Result | Source |
|---|---|---|
| Scripted steps that match the Mac in both of two runs | 445 of 593 (75.0%), 78 open-source apps (measured on kit 4.38.34, 2026-12-09) | [PARITY-4.38.34.md](../canon/docs/numbers/PARITY-4.38.34.md):24 |
| Steps matching per run, steps spoiled by live data or capture timing not counted | 78.3% (448 of 572) and 80.2% (462 of 576); 80.3% by majority of runs (measured on kit 4.38.34, 2026-12-09) | [PARITY-4.38.34.md](../canon/docs/numbers/PARITY-4.38.34.md):24 |
| Launch ladder, 104 apps: launch and stay up | 100 (measured on kit 4.38.34, 2026-12-09) | [PARITY-4.38.34.md](../canon/docs/numbers/PARITY-4.38.34.md):33 |
| Launch ladder, 104 apps: respond to input | 98 (measured on kit 4.38.34, 2026-12-09) | [PARITY-4.38.34.md](../canon/docs/numbers/PARITY-4.38.34.md):34 |
| Launch ladder: first screen matches the Mac | 55 of the 74 apps that have a Mac capture (measured on kit 4.38.34, 2026-12-09) | [PARITY-4.38.34.md](../canon/docs/numbers/PARITY-4.38.34.md):35 |
| Median time to ready, ladder, two runs | 8.60 s and 8.54 s (measured on kit 4.38.34, 2026-12-09) | [PARITY-4.38.34.md](../canon/docs/numbers/PARITY-4.38.34.md):36 |
| Median time to first UI, ladder, two runs | 6.67 s and 6.76 s (measured on kit 4.38.34, 2026-12-09) | [PARITY-4.38.34.md](../canon/docs/numbers/PARITY-4.38.34.md):37 |

The same scorer gave 450 of 593 (75.9%) on kit 4.38.33.1, so 5 steps were lost between the two ([PARITY-4.38.34.md](../canon/docs/numbers/PARITY-4.38.34.md):23-27). Each is a one-run timing flip, a known one-off or live data. One app (K2-ImageViewer) launches about 2.8 s slower on the ladder. Most of that comes from how the ladder starts two devices together (lines 42-45). One probe of an Ionic app (W3-IonicStarter) took 8.6 s to a complete first screen on kit 4.38.34 against 7.6 s on kit 4.38.26 (measured on kit 4.38.34, 2026-12-09; lines 46-51). These are one board on one box. Run-to-run swings of a few points are normal.

