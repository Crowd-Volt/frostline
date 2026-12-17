# What works

Which apps run, what is missing, and how close the screens come to Apple's Simulator on a Mac. Speed and density
numbers are on [numbers.md](numbers.md). The current list of known problems: [known issues](../canon/docs/ALPHA-KNOWN-ISSUES.md).

## Headline

- **React Native / Expo:** 6 of 6 apps with a Mac capture open and reach every scripted step, and 4 of 4 release-board core flows pass (kit 4.38.44, 2026-12-17). A separate corpus of 10 open-source React Native apps: 10 of 10 reach the right first screen (alpha-4.38.33, 2026-12-07).
- **76 open-source apps with a Mac capture:** 75 open, 74 reach every scripted step, and 42 match Apple's Simulator on every step in every run, 6 more in some runs (kit 4.38.44, 2026-12-17).
- **Release board:** 25 of 26 core flows pass (kit 4.38.44, 2026-12-16).
- Built for agents that drive React Native apps. Counted only where Apple's Simulator runs the app too; every gap is listed in [the numbers](../canon/docs/numbers/PARITY-4.38.44.md).

## What it does not do

Frostline is not Apple's Simulator, and it does not replace a Mac. You still need Xcode, on a Mac or a macOS CI runner, to build your app and to ship it to the App Store. App Store downloads are encrypted and do not run. It has one runtime, iOS 26.5. It does not look or behave exactly like Apple's Simulator. Counting only what Apple's Simulator itself runs, on kit 4.38.44 (2026-12-17): of 76 open-source apps with a Mac capture, 75 open, 74 reach every scripted step and 42 match the Mac on every step in every run; 25 of 26 release-board core flows pass ([the numbers](../canon/docs/numbers/PARITY-4.38.44.md)). SwiftUI, UIKit and React Native are the focus. Flutter support is a work in progress. 3D, Metal, games and maps are partial, everything is drawn on the CPU, there is no camera, and some apps crash. It is not a sandbox for code you do not trust: run it on a box that holds no secrets. Read [the known issues](../canon/docs/ALPHA-KNOWN-ISSUES.md) first.

## App kinds

Focus on SwiftUI, UIKit and React Native/Expo for everyday UI tests. Most web and hybrid apps also work.
**Flutter support is a work in progress.** Kotlin Multiplatform, .NET, 3D, Metal, games and maps have partial
coverage. The camera has no feed yet.

The figures in this table are from kit 4.38.44 (2026-12-16 and 2026-12-17), and count only what Apple's Simulator itself runs (an app that crashes on Apple's Simulator too is left out and listed in [the numbers](../canon/docs/numbers/PARITY-4.38.44.md)). "Open" means the app launches and draws its first screen, "reach" that every scripted step Apple's Simulator ran is reached, "match" that every counted step matches Apple's Simulator on a Mac, by screenshot and accessibility tree. Each holds only when it held in every run; (+N) are apps for which it held in some runs only, not counted. The release board runs scripted core flows with no per-step Mac capture.

| App kind | Status | Measured | Known gaps |
|---|---|---|---|
| React Native / Expo | works | Step board: 6 of 6 open, 6 of 6 reach, 3 of 6 match (+2). Release board: 4 of 4 core flows pass. A separate corpus of 10 open-source apps (alpha-4.38.33, older kit): 10 of 10 reach the right first screen in 8.5 to 12.7 s | Rocket.Chat and Joplin match in some runs only; the React Native Skia example's shader screen draws differently. Maps untested. 4 of the 10 corpus apps were built on Linux; the others were built on a Mac |
| SwiftUI | works | 17 of 17 open, 17 of 17 reach, 11 of 17 match (+1) | The misses include MapKit, material (blur) effects, layout, and live data or failures on the Mac side of the comparison |
| UIKit | works | 13 of 13 open, 13 of 13 reach, 9 of 13 match | Text metrics (Runestone), landscape (Moonlight), capture timing |
| Flutter | **Work in progress** | 9 of 10 open, 9 of 10 reach, 4 of 10 match (+2) | AppFlowy's first screen is not drawn when captured. Thunder: capture timing (inferred). Saber and Finamp: an accessibility tree or picture difference, not yet classified. FluffyChat and Immich match in some runs only |
| Web and hybrid (Capacitor, Ionic, Tauri) | works | 6 of 6 open, 6 of 6 reach, 4 of 6 match | WebGL is off until an app first asks for it. Logseq and Super Productivity: the accessibility tree differs (being re-examined) |
| Kotlin Multiplatform, .NET | partial | KMP/Compose: 8 of 8 open, 7 of 8 reach (+1), 2 of 8 match (+1). .NET MAUI and Toga: 3 of 3 open, 2 of 3 match. Avalonia crashes at launch on Apple's Simulator too | KotlinConf, ImageViewer and PeopleInSpace: capture timing. KaMPKit: the accessibility tree differs. Confetti reaches its last step in some runs only. Toga: map tiles (inferred) |
| 3D, Metal, games (SceneKit, RealityKit, SpriteKit, Bevy, emulators) | partial | 13 of 13 open, 13 of 13 reach, 7 of 13 match | Metal is drawn in software on the CPU. An app that links only SceneKit falls back to OpenGL and draws wrongly. RealityKit models are missing (VRMKit). Bevy shading differs. PPSSPP is caught at another moment of an animation. Swifty360's picture differs. ShapeScript's system document browser is drawn differently. Video in a Metal scene can stall at 3x |
| Maps (MapKit) | partial | Map captures that still showed the loading grid (3 map apps, 5 passes each): 18 of 40 before the fix now in alpha-4.38.33, 1 of 40 with it | No React Native maps app tested |
| Camera | not yet | Camera and microphone permission prompts work (1 app). The release board's camera app (its camera screen, not a capture) passes its core flow; Apple's Simulator has no camera either | No camera feed |

The gaps above are every app Apple's Simulator runs that Frostline does not yet match on kit 4.38.44, with the step that differs, in [PARITY-4.38.44.md](../canon/docs/numbers/PARITY-4.38.44.md) (lines 51-90). The step board runs two full runs, and a third run of the apps whose result differed. Fixes that are built but not released are not counted here.


## Parity with a Mac

Only what Apple's Simulator runs is counted: an app that crashes on Apple's Simulator too (5 apps: Avalonia, Dime, Loop, Element X and its ad-hoc build) is left out and listed, and steps spoiled on the Mac side (live data, a crashed Mac capture) are left out of their app's score. A result counts only when it held in every run.

| Measure | Result | Source |
|---|---|---|
| Step board, 76 open-source apps with a Mac capture: open | 75 of 76 (measured on kit 4.38.44, 2026-12-17) | [PARITY-4.38.44.md](../canon/docs/numbers/PARITY-4.38.44.md):17 |
| Step board: reach every scripted step | 74 of 76, +1 in some runs only (measured on kit 4.38.44, 2026-12-17) | [PARITY-4.38.44.md](../canon/docs/numbers/PARITY-4.38.44.md):17 |
| Step board: match the Mac on every step | 42 of 76, +6 in some runs only (measured on kit 4.38.44, 2026-12-17) | [PARITY-4.38.44.md](../canon/docs/numbers/PARITY-4.38.44.md):17 |
| Step board: first screen matches the Mac | 50 of 76, +4 in some runs only (measured on kit 4.38.44, 2026-12-17) | [PARITY-4.38.44.md](../canon/docs/numbers/PARITY-4.38.44.md):17 |
| React Native / Expo: open, reach, match | 6, 6 and 3 of 6, +2 match in some runs only; release board core flows 4 of 4 (measured on kit 4.38.44, 2026-12-17) | [PARITY-4.38.44.md](../canon/docs/numbers/PARITY-4.38.44.md):24 |
| Release board, 26 apps: core flow passes | 25 of 26, +1 on a retry only (measured on kit 4.38.44, 2026-12-16) | [PARITY-4.38.44.md](../canon/docs/numbers/PARITY-4.38.44.md):18 |

Against kit 4.38.34 on the same rules, 2 more apps open and 6 more match; one app (Toga) no longer matches, and 6 now match in some runs only ([PARITY-4.38.44.md](../canon/docs/numbers/PARITY-4.38.44.md):94-98). Every gap, with its reason, is in the same file (lines 51-90). These are one board on one box.
