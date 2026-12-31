# What works

Which apps run, what is missing, and how close the screens come to Apple's Simulator on a Mac. Speed and density
numbers are on [numbers.md](numbers.md). The current list of known problems: [known issues](../canon/docs/ALPHA-KNOWN-ISSUES.md).

## Headline

- **React Native / Expo:** 6 of 6 apps with a Mac capture open and reach every scripted step, 5 of 6 match Apple's Simulator on every step, and 4 of 4 release-board core flows pass (kit 4.38.45, 2026-12-17). A separate corpus of 10 open-source React Native apps: 10 of 10 reach the right first screen (alpha-4.38.33, 2026-12-07).
- **76 open-source apps with a Mac capture:** 75 open and 75 reach every scripted step (1 more in some runs), and 48 match Apple's Simulator on every step in every run, 1 more in some runs (kit 4.38.45, 2026-12-17; the 42 apps that matched on kit 4.38.44 were not run again).
- **Release board:** 26 of 26 core flows pass, all on the first try (kit 4.38.45, 2026-12-17).
- Built for agents that drive React Native apps. Counted only where Apple's Simulator runs the app too; every gap is listed in [the numbers](../canon/docs/numbers/PARITY-4.38.45.md).

## What it does not do

Frostline is not Apple's Simulator, and it does not replace a Mac. You still need Xcode, on a Mac or a macOS CI runner, to ship your app to the App Store, and to build an app that our [build tools](../buildkit/README.md) (alpha) cannot build on Linux yet: they take Xcode projects, also those of React Native, Expo, Flutter and CocoaPods, and [here is what they do not take](../buildkit/README.md#what-does-not-work-yet). App Store downloads are encrypted and do not run. It runs iOS 26.5, and [iOS 27.2, early](#ios-272-early), if you set it up. It does not look or behave exactly like Apple's Simulator. Counting only what Apple's Simulator itself runs, on kit 4.38.45 (2026-12-17): of 76 open-source apps with a Mac capture, 75 open, 75 reach every scripted step and 48 match the Mac on every step in every run; 26 of 26 release-board core flows pass ([the numbers](../canon/docs/numbers/PARITY-4.38.45.md)). SwiftUI, UIKit and React Native are the focus. Flutter support is a work in progress. 3D, Metal, games and maps are partial, everything is drawn on the CPU, and some apps crash. The camera shows a still picture, a QR code or a test pattern, not video. It is not a sandbox for code you do not trust: run it on a box that holds no secrets. Read [the known issues](../canon/docs/ALPHA-KNOWN-ISSUES.md) first.

On every iOS here, `BADownloadManager.fetchCurrentDownloads` in its callback form may never call back. No BackgroundAssets service runs on a device,
and iOS's framework can drop the refusal. This happens more often than in 0.4.0, so give such a call a time limit of your own.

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

The list on your box also names the iPhone Duo, the iPhone that folds (`iphone-duo` starts it opened, `iphone-duo-closed` closed). It
runs on an iOS 27.2 of its own, which is set up beside the default one: see [the iPhone Duo](#iphone-duo).

**Apps run on iOS 26.5 (build 23F77) unless you ask for iOS 27.2 (build 24B8117), which is early.** No other version works yet, 27.0, 27.1
and 27.3 included. [Where does iOS come from?](install.md#where-does-ios-come-from)

### iOS 27.2 (early)

iOS 27.2 is new here, and some things do not work on it yet. It goes beside iOS 26.5, never in its place: a device runs 26.5 unless you name 27.2,
and an install that does not ask for 27.2 downloads nothing of it. Set it up once on the box, then name it for a device:

```sh
frostline setup --runtime 27.2          # on an installed box it prints the one command for root
frostline up MyApp --runtime 27.2
```

It takes 8.3 GB from Apple and about 23 GB more on the disk. More about it, and how to take it off again:
[install.md](install.md#ios-272-beside-ios-265-early).

What does not work yet, or differs from iOS 26.5 here:

- **UI tests.** `frostline test xctest Products/ --runtime 27.2` runs unit and UI tests, with the XCTest files of your own Xcode
  ([how](../canon/docs/TESTING.md#on-ios-272-early)). Far fewer tests have run there than on iOS 26.5. `frostline appium` runs on iOS 26.5 only.
- **Apps built with the iOS 27 SDK that do not use scenes.** iOS 27 itself ends them, as on a Mac. `up` says so.
- **Settings, just after its start.** For about 1.5 seconds the search field has no glass yet, as on iOS 26.5, and a row of the list shows under it.
- **Web pages with WebGL.** It is missing.
- **Maps.** The first map picture on a new device is an empty grid. The second one is right. On a new device the pins of a map can also lack their
  balloons until the page with the map is opened again.
- **Contacts with `--auto-allow-alerts`.** iOS 27 asks in two steps: an alert, then a page where a person shares all contacts or picks some. The option
  answers the alert only. In CI, use `frostline device privacy grant com.example.myapp contacts` before the app asks.
- **Location.** While an app uses the location, iOS 27.2 also asks two of Apple's location servers that iOS 26.5 does not ask:
  `gsp-ssl.ls.apple.com` and `gspx-ssl.ls.apple.com`.
- **Health.** The sheet that asks for permission does not come. A workout that an app starts some minutes after its first one can stay without an answer.
- **RealityKit.** Some apps with a RealityKit scene end.
- **The zoom from a picture to its page** (`navigationTransition(.zoom)`). It costs more time per picture than on iOS 26.5, where an empty glass
  that grows with the page is left out.
- **Memory.** A device with a small app takes about 10 to 40 MiB more than on iOS 26.5 (our sample app: 232 MiB against 208 to 219 on one machine,
  234 against 197 to 222 on another). It is iOS's own services that take it, not the app. A device with Settings takes less than on iOS 26.5.
- **`frostline view --drawn`.** It draws nothing itself yet and shows the device's pictures, as `frostline view` does.
- **Keyboard.** iOS 27 leaves the on-screen keyboard and the words above its keys to an app of Apple's that no device here runs. So four of Apple's
  feature flags are off on a device with iOS 27.2, and the keyboard is drawn as on iOS 26: `UIKit/keyboard_frontboard_scenes`,
  `UIKit/kbarbiter_in_inputui`, `TextInputUI/inputui_candidate_generation_flow` and `KeyboardArbiter/DeferringGraph`. No file of Apple's is
  changed for it. The keyboard can look different from a Mac's.

The figures on this page are from iOS 26.5. Nothing on it was compared with a Mac on iOS 27.2 yet.

### iPhone Duo

The iPhone Duo has two screens: one outside, 466 x 678 points, and one inside, 951 x 669 points as the opened phone lies in the hand.
Apple gives it a build of iOS 27.2 of its own, which is early here, as [iOS 27.2](#ios-272-early) is.

**Try your app closed, half open and open:**

```sh
frostline setup --runtime 27.2-duo                                       # once per machine: this phone's iOS, from Apple
frostline up MyApp --device-type iphone-duo-closed --runtime 27.2-duo    # starts closed; iphone-duo starts opened
frostline look --out closed.png
frostline device posture half                                            # the app goes on, on the inner screen
frostline look --out half.png
frostline device posture open
frostline look --out open.png
```

`setup` downloads about 9 GB and takes about 23 GB more on the disk. It prints one command with `sudo` instead when Frostline is installed for
the whole machine. It takes some minutes on a local disk and up to an hour on a cloud machine's network disk. To start half open, add
`--posture half` to `up`. `frostline status` says how the phone stands.

**In CI:** the action takes the same two names, see [An iPhone Duo in CI](ci.md#an-iphone-duo-in-ci).

**Fold it in a flow.** `devicePosture` is a step of Frostline's own, so a flow with it runs here only:

```yaml
- launchApp
- takeScreenshot: closed
- devicePosture: half        # closed, half or open
- assertVisible: Ingredients
```

**Fold it in a UI test** with Xcode's own words, in radians. `frostline test xctest` takes `--device-type` and `--runtime` as `up` does:

```swift
XCUIDevice.shared.hinge?.angle = 130 * .pi / 180    // half open; 0 is closed, .pi is open
```

**Fold it from a script** ([every call](reference/agent-api.md)): `d.device.posture("half")`, or `d.device.posture("open", {motion: true})` for the
movement.

**See it fold,** as a film:

```sh
frostline record fold --video --background
frostline device posture open; sleep 1; frostline device posture closed; sleep 1
frostline record --stop fold                                             # fold/video.mp4
```

In the film the outer picture blurs and darkens away from the spine, and the inner one comes into focus. Opening takes 1.4 seconds,
closing 0.7. A plain `frostline device posture` goes to the end at once, so that a script waits for nothing; `--motion` asks for the
movement, and the answer then comes when the phone lies still.

**A React Native app** takes the phone's kind through `rn up`:
`frostline rn up MyApp --up-option=--device-type=iphone-duo --up-option=--runtime=27.2-duo`.

What an app sees:

- **The app goes on.** It moves to the other screen: same process, a new size, new size classes, the other safe area, the clock in its
  column at the side (across the top in an app that was built with an SDK before 27). The answer names the size, and the fold's place
  while the phone is half open.
- **The command answers when the app is there.** The next tap, `look` or `record` is on the screen that is lit; the other one is dark.
  Most apps are there within half a second, with the keyboard up in about one.
- **An app that listens to the hinge** (`onHingeChange`, `UIHingeInteraction`) hears it move, 30 angles a second for at most 0.6
  seconds. Half open is 134 degrees. Every other app is there at once.
- **`UIScreen.main` is the outer screen**, also while the phone is open: an open app stands on a second screen. Take the size from the
  view, the window or the scene.
- **`frostline device rotate` turns it too.** The inner screen turns every app; on the outer one the app has its say.
- **A recording goes on over a fold.** Its pictures are as large as both screens, the lit one in the middle and black around it, and the
  answer's `screens` says from which picture on which screen was lit. A take of a part of the screen (`--region`) or in the panel's own
  pixels (`--native`) ends at the fold and says so.

What does not work yet:

- **Two apps side by side.** One app fills the open screen.
- **Both screens at once.** One screen is lit at a time, also while the phone opens.
- **The keyboard on the outer screen** stands 3 points too low once the phone was open. While no keyboard is up, `keyboardLayoutGuide` is
  as wide as the inner screen, also on the outer one.
- **The order of two calls.** From half open to closed an app hears of its new size classes right after its window has moved, not before.
  From open to half open the hinge goes straight to "partially open".
- `UIDevice.current.orientation` is unknown until the phone is turned for the first time, and the screen's colours are sRGB, not P3. Both
  are so on every phone here.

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
