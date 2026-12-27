# What works

Which apps run, what is missing, and how close the screens come to Apple's Simulator on a Mac. Speed and density
numbers are on [numbers.md](numbers.md). The current list of known problems: [known issues](../canon/docs/ALPHA-KNOWN-ISSUES.md).

## Headline

- **React Native / Expo:** 6 of 6 apps with a Mac capture open and reach every scripted step, 5 of 6 match Apple's Simulator on every step, and 4 of 4 release-board core flows pass (kit 4.38.45, 2026-12-17). A separate corpus of 10 open-source React Native apps: 10 of 10 reach the right first screen (alpha-4.38.33, 2026-12-07).
- **76 open-source apps with a Mac capture:** 75 open and 75 reach every scripted step (1 more in some runs), and 48 match Apple's Simulator on every step in every run, 1 more in some runs (kit 4.38.45, 2026-12-17; the 42 apps that matched on kit 4.38.44 were not run again).
- **Release board:** 26 of 26 core flows pass, all on the first try (kit 4.38.45, 2026-12-17).
- Built for agents that drive React Native apps. Counted only where Apple's Simulator runs the app too; every gap is listed in [the numbers](../canon/docs/numbers/PARITY-4.38.45.md).

## What it does not do

Frostline is not Apple's Simulator, and it does not replace a Mac. You still need Xcode, on a Mac or a macOS CI runner, to ship your app to the App Store and to build most apps. Plain Swift and Xcode projects also build on Linux, with our [build tools](../buildkit/README.md) (alpha). App Store downloads are encrypted and do not run. It has one runtime, iOS 26.5. It does not look or behave exactly like Apple's Simulator. Counting only what Apple's Simulator itself runs, on kit 4.38.45 (2026-12-17): of 76 open-source apps with a Mac capture, 75 open, 75 reach every scripted step and 48 match the Mac on every step in every run; 26 of 26 release-board core flows pass ([the numbers](../canon/docs/numbers/PARITY-4.38.45.md)). SwiftUI, UIKit and React Native are the focus. Flutter support is a work in progress. 3D, Metal, games and maps are partial, everything is drawn on the CPU, and some apps crash. The camera shows a still picture, a QR code or a test pattern, not video. It is not a sandbox for code you do not trust: run it on a box that holds no secrets. Read [the known issues](../canon/docs/ALPHA-KNOWN-ISSUES.md) first.

## Devices and iOS version

Choose a device with `frostline up MyApp --device-type iphone-air`. A similar model's name works too:
`--device-type "iPhone 16 Pro"` gives its screen size, as an iPhone 17. `frostline device types` prints the list on your box.

| Device | `--device-type` | Screen (points) | Also stands in for |
|---|---|---|---|
| iPhone 17 (the default) | `iphone-17` | 402 x 874 | iPhone 16 Pro, iPhone 17 Pro |
| iPhone 17 Pro Max | `iphone-17-pro-max` | 440 x 956 | iPhone 16 Pro Max |
| iPhone Air | `iphone-air` | 420 x 912 | |
| iPhone 16 | `iphone-16` | 393 x 852 | iPhone 15, iPhone 15 Pro |
| iPhone 16 Plus | `iphone-16-plus` | 430 x 932 | iPhone 15 Plus, iPhone 15 Pro Max |
| iPad (A16) | `ipad-a16` | 820 x 1180 | iPad (10th generation), iPad Air (4th generation), iPad Air (5th generation), iPad Air 11-inch (M2), iPad Air 11-inch (M3) |

The list on your box also names the iPhone Duo (`iphone-duo`, `iphone-duo-closed`), but it does not start: it
needs iOS 27.1 or later.

**iOS 26.5 (build 23F77) is the only version apps run on.** Other versions, iOS 27 included, do not work yet.
[Where does iOS come from?](install.md#where-does-ios-come-from)

### iPad

`ipad-a16` is one iPad: the screen of the iPad (A16), 820 x 1180 points at 2x. Apps see an iPad (`UIUserInterfaceIdiom.pad`), so split
views, popovers and the iPad's own layouts appear, and `frostline device rotate` turns it to all four sides.

What is missing:

- Two apps side by side, Slide Over, Stage Manager and windows of any other size. One app fills the screen.
- Apps made for iPhone only. An iPad shows them in a window of an iPhone's size; `up` refuses them here and says so.
- The Pencil, a trackpad and a hardware keyboard's shortcuts bar.
- Other iPad sizes: the iPad mini, the 13-inch iPads and the iPad Pro.
- Comparison with Apple's Simulator. The figures on this page are from iPhones.

## App kinds

Focus on SwiftUI, UIKit and React Native/Expo for everyday UI tests. Most web and hybrid apps also work.
**Flutter support is a work in progress.** Kotlin Multiplatform, .NET, 3D, Metal, games and maps have partial
coverage. Apps get a camera (a still picture, a QR code or a test pattern), motion sensors and Bluetooth LE from `frostline device camera`, `device motion` and `device bluetooth`; Bluetooth LE is the central role only. An Appium or WebdriverIO suite drives an app through `frostline appium`, one app per run ([Appium](../canon/docs/APPIUM.md)). The limits of each are in [known issues](../canon/docs/ALPHA-KNOWN-ISSUES.md).

The figures in this table are from kit 4.38.45 (2026-12-17; the apps that matched on kit 4.38.44 on 2026-12-16 and 2026-12-17 were not run again), and count only what Apple's Simulator itself runs (an app that crashes on Apple's Simulator too is left out and listed in [the numbers](../canon/docs/numbers/PARITY-4.38.45.md)). "Open" means the app launches and draws its first screen, "reach" that every scripted step Apple's Simulator ran is reached, "match" that every counted step matches Apple's Simulator on a Mac, by screenshot and accessibility tree. Each holds only when it held in every run; (+N) are apps for which it held in some runs only, not counted. The release board runs scripted core flows with no per-step Mac capture.

| App kind | Status | Measured | Known gaps |
|---|---|---|---|
| React Native / Expo | works | Step board: 6 of 6 open, 6 of 6 reach, 5 of 6 match. Release board: 4 of 4 core flows pass. A separate corpus of 10 open-source apps (alpha-4.38.33, older kit): 10 of 10 reach the right first screen in 8.5 to 12.7 s | Rocket.Chat: the system document browser is not shown at its cancel step (inferred). Maps untested. 4 of the 10 corpus apps were built on Linux; the others were built on a Mac |
| SwiftUI | works | 17 of 17 open, 17 of 17 reach, 12 of 17 match | The misses include MapKit, material (blur) effects, layout, and live data or failures on the Mac side of the comparison |
| UIKit | works | 13 of 13 open, 13 of 13 reach, 9 of 13 match | Text metrics (Runestone), landscape (Moonlight), capture timing |
| Flutter | **Work in progress** | 9 of 10 open (+1), 9 of 10 reach (+1), 5 of 10 match (+1) | AppFlowy's first screen is drawn in some runs only. Thunder: capture timing (inferred). Saber and Finamp: an accessibility tree or picture difference, not yet classified. Immich matches in some runs only |
| Web and hybrid (Capacitor, Ionic, Tauri) | works | 6 of 6 open, 6 of 6 reach, 4 of 6 match | WebGL is off until an app first asks for it. Logseq and Super Productivity: the accessibility tree differs (being re-examined) |
| Kotlin Multiplatform, .NET | partial | KMP/Compose: 8 of 8 open, 8 of 8 reach, 4 of 8 match. .NET MAUI and Toga: 3 of 3 open, 2 of 3 match. Avalonia crashes at launch on Apple's Simulator too | KotlinConf: list rows past the screen edge are not prepared ahead as on the Mac. PeopleInSpace and Toga: map tiles. KaMPKit: the accessibility tree differs. Bikeshare: text metrics (inferred) |
| 3D, Metal, games (SceneKit, RealityKit, SpriteKit, Bevy, emulators) | partial | 13 of 13 open, 13 of 13 reach, 7 of 13 match | Metal is drawn in software on the CPU. An app that links only SceneKit falls back to OpenGL and draws wrongly. RealityKit models are missing (VRMKit). Bevy shading differs. PPSSPP: capture timing. Swifty360's picture differs. ShapeScript's system document browser is not shown. Video in a Metal scene can stall at 3x |
| Maps (MapKit) | partial | Map captures that still showed the loading grid (3 map apps, 5 passes each): 18 of 40 before the fix now in alpha-4.38.33, 1 of 40 with it | No React Native maps app tested |
| Camera | partial | Camera and microphone permission prompts work (1 app). The release board's camera app (its camera screen, not a capture) passes its core flow; Apple's Simulator has no camera either | From 0.2.0 the camera shows a still picture, a QR code or a test pattern, not video or a webcam. Turn it on before the app opens its camera screen |

The gaps above are every app Apple's Simulator runs that Frostline does not yet match on kit 4.38.45, with the step that differs, in [PARITY-4.38.45.md](../canon/docs/numbers/PARITY-4.38.45.md) (lines 52-84). The step board runs two full runs, and a third run of the apps whose result differed. Fixes that are built but not released are not counted here.


## Parity with a Mac

Only what Apple's Simulator runs is counted: an app that crashes on Apple's Simulator too (5 apps: Avalonia, Dime, Loop, Element X and its ad-hoc build) is left out and listed, and steps spoiled on the Mac side (live data, a crashed Mac capture) are left out of their app's score. A result counts only when it held in every run. Kit 4.38.45 ran again the 34 step-board apps that missed on kit 4.38.44; the 42 that matched there keep that result.

| Measure | Result | Source |
|---|---|---|
| Step board, 76 open-source apps with a Mac capture: open | 75 of 76, +1 in some runs only (measured on kit 4.38.45, 2026-12-17) | [PARITY-4.38.45.md](../canon/docs/numbers/PARITY-4.38.45.md):18 |
| Step board: reach every scripted step | 75 of 76, +1 in some runs only (measured on kit 4.38.45, 2026-12-17) | [PARITY-4.38.45.md](../canon/docs/numbers/PARITY-4.38.45.md):18 |
| Step board: match the Mac on every step | 48 of 76, +1 in some runs only (measured on kit 4.38.45, 2026-12-17) | [PARITY-4.38.45.md](../canon/docs/numbers/PARITY-4.38.45.md):18 |
| Step board: first screen matches the Mac | 53 of 76, +2 in some runs only (measured on kit 4.38.45, 2026-12-17) | [PARITY-4.38.45.md](../canon/docs/numbers/PARITY-4.38.45.md):18 |
| React Native / Expo: open, reach, match | 6, 6 and 5 of 6; release board core flows 4 of 4 (measured on kit 4.38.45, 2026-12-17) | [PARITY-4.38.45.md](../canon/docs/numbers/PARITY-4.38.45.md):25 |
| Release board, 26 apps: core flow passes | 26 of 26, all on the first try (measured on kit 4.38.45, 2026-12-17) | [PARITY-4.38.45.md](../canon/docs/numbers/PARITY-4.38.45.md):19 |

Against kit 4.38.44 on the same rules, 6 more apps match (FluffyChat, ImageViewer, Confetti, Joplin, React Native Skia, Yattee) and Confetti now reaches every step; Rocket.Chat, which matched in some runs on kit 4.38.44, matches in none ([PARITY-4.38.45.md](../canon/docs/numbers/PARITY-4.38.45.md):88-92). Every gap, with its reason, is in the same file (lines 52-84). These are one board on one box.
