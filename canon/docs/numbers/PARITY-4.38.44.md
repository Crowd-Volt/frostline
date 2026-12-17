# Parity of kit 4.38.44 with Apple's Simulator on a Mac

Kit 4.38.44, measured 2026-12-16 and 2026-12-17 on one arm64 Linux cloud VM. MEASURED = read from the board's records. INFERRED = a reading of them.

## Method

- The reference is Apple's iOS 26.5 Simulator (23F77) on a Mac, captured with Xcode 27.2. Frostline runs the same apps with the same scripted taps, and each step is compared with the Mac's capture by screenshot and accessibility tree.
- Only what Apple's Simulator runs is counted. An app that crashes or never shows a screen on Apple's Simulator too is left out of every count and listed below. A step spoiled on the Mac side (live server data that changed, a Mac capture taken mid-animation or of a crashed app) is left out of that app's score.
- Three stages per app, each inside the one before: **open** (the app launches and draws its first screen), **reach** (every scripted step Apple's Simulator ran is reached), **match** (every counted step matches the Mac).
- A stage counts only when it held in every run: two full runs, and a third run of the apps whose result differed. A stage that held in some runs only is shown apart ("in some runs only"), never counted. On the release board, an app whose core flow failed its first try and passed its retry is shown apart the same way ("on a retry only").
- Two sets: the step board of 76 open-source apps that have a Mac capture, and the release board (its run 20261216T214121Z), whose apps have scripted core flows but no per-step Mac capture: open and reach only.

## Headline (MEASURED)

| | open | reach | match | first screen matches |
|---|---|---|---|---|
| Step board, 76 apps | 75 of 76 | 74 of 76 (+1 in some runs only) | 42 of 76 (+6 in some runs only) | 50 of 76 (+4 in some runs only) |
| Release board, 26 apps | 26 of 26 | 25 of 26 (+1 on a retry only) (core flow passes) | no Mac capture | |

## By kind of app (MEASURED)

| | step board: open | reach | match | release board: open | core flow |
|---|---|---|---|---|---|
| React Native / Expo | 6 of 6 | 6 of 6 | 3 of 6 (+2 in some runs only) | 4 of 4 | 4 of 4 |
| Native Swift: SwiftUI and UIKit (on the release board also its SpriteKit and SceneKit games) | 30 of 30 | 30 of 30 | 20 of 30 (+1 in some runs only) | 17 of 17 | 16 of 17 (+1 on a retry only) |
| Other: Flutter, Kotlin Multiplatform, .NET, web and hybrid, games and graphics engines | 39 of 40 | 38 of 40 (+1 in some runs only) | 19 of 40 (+3 in some runs only) | 5 of 5 | 5 of 5 |

## Step board by framework (MEASURED)

(+N) = in some runs only, not counted.

| framework | apps | open | reach | match |
|---|--:|---|---|---|
| React Native / Expo | 6 | 6 of 6 | 6 of 6 | 3 of 6 (+2) |
| SwiftUI | 17 | 17 of 17 | 17 of 17 | 11 of 17 (+1) |
| UIKit | 13 | 13 of 13 | 13 of 13 | 9 of 13 |
| Flutter | 10 | 9 of 10 | 9 of 10 | 4 of 10 (+2) |
| Web and hybrid (Capacitor, Ionic, Tauri and others) | 6 | 6 of 6 | 6 of 6 | 4 of 6 |
| Kotlin Multiplatform / Compose | 8 | 8 of 8 | 7 of 8 (+1) | 2 of 8 (+1) |
| Other toolkits (.NET MAUI, Toga) | 3 | 3 of 3 | 3 of 3 | 2 of 3 |
| Games and graphics (SceneKit, RealityKit, SpriteKit, Bevy, emulators) | 13 | 13 of 13 | 13 of 13 | 7 of 13 |

## Apps Apple's Simulator cannot run either (left out; MEASURED)

- N3-Avalonia: aborts at launch on Apple's Simulator too, on an unhandled .NET exception
- dime: crashes at launch on Apple's Simulator too (CloudKit without an iCloud entitlement)
- elementx: stops on Apple's Simulator too ("User session not setup") before its core flow ends
- elementx-adhoc: Apple's Simulator refuses to launch this ad-hoc signed build (keychain access groups); Frostline launches it, see the gaps
- loop: crashes at launch on Apple's Simulator too (Siri preferences without the Siri entitlement)

## Gaps: where Frostline does not match an app Apple's Simulator runs

| app | set | stage | reason |
|---|---|---|---|
| F2-Thunder | step board | match: fails in every run | captured before the app finished drawing, or the app works at another pace (step 00-first), INFERRED: the cause found on an earlier kit |
| F4-Saber | step board | match: fails in every run | the accessibility tree differs (not yet classified) (step 00-first) |
| F5-AppFlowy | step board | open: fails in every run | the first screen was not drawn when captured (step 00-first) |
| F6-FluffyChat | step board | match: fails in some runs | matched in 1 of 3 runs (step 09-sign-in) |
| F7-Finamp | step board | match: fails in every run | the picture differs while the accessibility tree matches (not yet classified) (step 02-tab-2) |
| F9-Immich | step board | match: fails in some runs | matched in 2 of 3 runs (step 06-settings) |
| G10-Bevy | step board | match: fails in every run | Bevy shader output differs (step 06-test-button), INFERRED: the cause found on an earlier kit |
| G2-ShapeScript | step board | match: fails in every run | the system document browser is drawn differently (step 00-first), INFERRED: the cause found on an earlier kit |
| G3-VRMKit | step board | match: fails in every run | 3D model missing (RealityKit) (step 00-first), INFERRED: the cause found on an earlier kit |
| G4-Swifty360 | step board | match: fails in every run | the picture differs while the accessibility tree matches (not yet classified) (step 00-first) |
| G8-PPSSPP | step board | match: fails in every run | an animation caught at another moment than on the Mac (step 06-homebrew-tab), INFERRED: the cause found on an earlier kit |
| K1-KotlinConf | step board | match: fails in every run | captured before the app finished drawing, or the app works at another pace (step 06-reject) |
| K2-ImageViewer | step board | match: fails in every run | captured before the app finished drawing, or the app works at another pace (step 06-toggle-gallery) |
| K3-Confetti | step board | reach: fails in some runs | matched in 2 of 3 runs (step 08-kotlinconf) |
| K4-PeopleInSpace | step board | match: fails in every run | captured before the app finished drawing, or the app works at another pace (step 00-first) |
| K5-KaMPKit | step board | match: fails in every run | the accessibility tree differs (not yet classified) (step 00-first) |
| R1-RocketChat | step board | match: fails in some runs | matched in 2 of 3 runs (step 07-cancel) |
| R2-Joplin | step board | match: fails in some runs | matched in 1 of 3 runs (step 03-row-1) |
| R7-Skia | step board | match: fails in every run | the picture differs while the accessibility tree matches (not yet classified) (step 08-shaders-gambit) |
| S10-Metropolist | step board | match: fails in every run | map tiles draw differently (MapKit) (step 10-tab-map), INFERRED: the cause found on an earlier kit |
| S16-whisper | step board | match: fails in every run | captured before the app finished drawing, or the app works at another pace (step 07-bench), INFERRED: the cause found on an earlier kit |
| S18-CodeApp | step board | match: fails in every run | the keyboard bar differs (step 07-new-file-link), INFERRED: the cause found on an earlier kit |
| S19-bitchat | step board | match: fails in every run | a system alert covers the step (step 00-first), INFERRED: the cause found on an earlier kit |
| S22-Yattee | step board | match: fails in some runs | matched in 1 of 3 runs (step 00-first) |
| S8-BackyardBirds | step board | match: fails in every run | differs from the Mac; the earlier cause is gone, being re-examined (step 02-tab-2) |
| U1-Runestone | step board | match: fails in every run | text layout differs (font metrics) (step 04-back), INFERRED: the cause found on an earlier kit |
| U9-Moonlight | step board | match: fails in every run | landscape layout differs (step 00-first), INFERRED: the cause found on an earlier kit |
| W1-Logseq | step board | match: fails in every run | differs from the Mac; the earlier cause is gone, being re-examined (step 00-first) |
| W7-05-outrun | step board | match: fails in every run | map tiles draw differently (MapKit) (step 09-record), INFERRED: the cause found on an earlier kit |
| W7-12-overland | step board | match: fails in every run | map tiles draw differently (MapKit) (step 00-first), INFERRED: the cause found on an earlier kit |
| W7-15-herebedragons | step board | match: fails in every run | a SceneKit app that falls back to OpenGL draws wrongly (step 00-first), INFERRED: the cause found on an earlier kit |
| W7-23-bikeshare | step board | match: fails in every run | text layout differs (font metrics) (step 01-austria), INFERRED: the cause found on an earlier kit |
| W7-24-superproductivity | step board | match: fails in every run | differs from the Mac; the earlier cause is gone, being re-examined (step 02-planner) |
| W8-Toga | step board | match: fails in every run | map tiles draw differently (MapKit) (step 00-first), INFERRED: the cause found on an earlier kit |
| spacequest | release board | reach: first try failed, retry passed | on the first try the joystick swipe did not move the ship (the game ran; the box ran 4 devices at once); the retry passed, and 45 reruns on this kit pass (30 alone, 15 under CPU load). Investigating |
| elementx-adhoc | release board | launch: differs from Apple | Apple's Simulator refuses to launch this ad-hoc signed build; Frostline launches it, then its sign-in stops at step 5 ("Password" is not shown). Not compared with Apple, since Apple never runs it |

On the release board, 1 app's first try was refused by the board itself before the app started (its device was still up from the app before); the board's own retry passed and it is counted as a pass.

The release board's camera app (HorizonCamera) passed every step of its core flow, which opens the camera screen; the board still marked that flow hardware-gated, an outdated mark (it was set when the screen showed a Metal alert, which this kit no longer shows), so it counts as a pass here. Apple's Simulator has no camera feed either.

## Compared with kit 4.38.34 (same rules, MEASURED)

- open: 2 more (G4-Swifty360, S18-CodeApp); 0 fewer
- reach: 2 more (G4-Swifty360, S18-CodeApp); 1 fewer (K3-Confetti now in some runs only)
- match: 6 more (G1-Glide, S17-YOLO, S4-SwiftRadio, S5-GRDBDemo, S7-SwiftPizza, W7-08-swifthub); 7 fewer (F6-FluffyChat now in some runs only, F9-Immich now in some runs only, K3-Confetti now in some runs only, R1-RocketChat now in some runs only, R2-Joplin now in some runs only, S22-Yattee now in some runs only, W8-Toga)

These are one board on one box. A few steps change between two identical runs (about 13 of 652 on the last measurement), which is why a stage counts only when every run agrees.
