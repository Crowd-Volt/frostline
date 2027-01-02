# buildkit: build iOS simulator apps on Linux

`flb` builds an app for the iOS simulator on an arm64 Linux machine, without a Mac, and shows it on a Frostline phone.

```bash
flb new Hello          # make a small SwiftUI app
flb run Hello          # build it and show it on a phone
flb dev Hello          # the same, and then each edit that you save goes to the phone by itself
flb test MyApp         # run the unit tests and UI tests of a project of yours
flb build MyApp        # only build it; the last line is the path of the .app
flb xcodebuild -scheme MyApp -sdk iphonesimulator build    # or keep the line that your project has for a Mac
flb ipa MyApp          # an .ipa for a real iPhone, signed for nobody
```

It builds Xcode projects and workspaces, with pods and packages, and apps of React Native, Expo, Flutter and Kotlin Multiplatform. This is alpha
software. What it cannot build yet stands [below](#what-does-not-work-yet).

**Build only projects you trust.** A build runs the project's own scripts, macros, package plugins and package manifests, and those of the packages it
fetches. With CocoaPods and npm it also runs the scripts of every pod and every npm package that comes with the project, with Flutter the build hooks
of its Dart packages, and with Kotlin the project's Gradle build and its plugins. All of them have your rights and the network, as on any machine that
builds an app. No wall stands around a build, and none that holds a hostile app stands around the phone ([SECURITY.md](../SECURITY.md)). Use a machine
without secrets on it.

## Install

You need:

- an arm64 Linux machine with Ubuntu 24.04, 4 processors, 16 GB of memory and 40 GB of free disk
- a copy of [Apple's SDK](#apples-sdk), which you bring yourself
- to show an app, [Frostline](../README.md#quickstart), which asks for 45 GB more

Clone this repository with `git`, and in its folder:

```bash
buildkit/toolchain/setup.sh --from-xip ~/Xcode.xip
export PATH=~/buildkit-tc/bin:$PATH
```

Setup installs the Ubuntu packages it needs with `sudo` (`--no-apt` only names them). Everything else goes into one folder, `~/buildkit-tc`
(`--prefix DIR` takes another one), with the SDK beside it in `~/buildkit-tc-sdk`. It fetches Swift, LLVM's tools, CocoaPods and a signing tool, each
checked against a sum in this folder. The engine, the compilers for asset catalogs, storyboards and Metal shaders, the macro plugins and a few helper
functions of clang it compiles from source, at pinned versions and with our patches. That takes about 20 minutes on 4 processors. After an update run
it again without `--from-xip`: it builds again only what changed.

To remove the tools, delete `~/buildkit-tc*`, `~/.cache/buildkit` and `~/.cache/flb` (or `/var/tmp/flb-NAME`, [see below](#where-things-lie)). The
folders of the package managers may belong to other projects of yours too: `~/.cache/org.swift.swiftpm`, `~/.swiftpm`, `~/.cache/CocoaPods`,
`~/.cocoapods`, `~/.pub-cache` and `~/.gradle`.

### Apple's SDK

An app for the simulator is compiled against Apple's iOS simulator SDK, which is part of Xcode. **It is not in this repository, and nothing here
downloads it.** You bring your own copy, in one of two ways:

- `--from-xip Xcode.xip`: the file you downloaded from [Apple's developer site](https://developer.apple.com/download/all/) yourself. Setup takes the
  simulator SDK out of it and checks the sums inside the file; Apple's own signature on it is not checked. **Not yet tried with a file straight from
  Apple**, only with archives in that form that we packed ourselves, one of them with the whole SDK. If it stops at yours, take the second way, and
  please open an issue.
- `--sdk iPhoneSimulator.sdk`: the folder, copied from a Mac of yours. It lies in
  `Xcode.app/Contents/Developer/Platforms/iPhoneSimulator.platform/Developer/SDKs`. Tests need [two more folders](docs/tests.md#the-xctest-files) of
  the same Xcode.

**Apple's agreement for Xcode and its SDKs allows them on Apple computers only.** Using the SDK on Linux is your own decision, and so is what your use
of it means. Setup says this once and asks before it goes on (`--accept-sdk-notice` answers for a script). The SDK and everything that is made from it
stay on your machine.

The tools were tried with the SDK of Xcode 27.3; setup takes that of 27.2 too. An app that has an older deployment target runs on older versions of
iOS as usual.

## Your own project

Give `flb` the folder that holds the project. It finds the workspace, the `.xcodeproj` or the `Podfile` in it, or a `Package.swift`, or takes the
`.swift` files as they are. It builds the app in the configuration `Debug`, or without one of that name in the one in which a scheme of the project
starts it. With several apps in the project it stops and lists them.

- `--scheme NAME` builds by a scheme of the project, `--target NAME` one target, `--config NAME` another configuration
- `--ios 26.5` builds an app that is made for a newer iOS than the phone has for the phone's, and changes nothing in the project. A Swift package
  names its iOS in `Package.swift`, and only there it can be changed
- `--jobs 1` lets one compiler run at a time, for a machine with little memory

**React Native and Expo** need Metro in a Debug build, and an Expo project that uses only the modules of Expo Go needs no build at all: [React Native
and Expo](docs/react-native.md). **Flutter**: `flb` fetches the release that your project was made with, and `flb run my_app --hot` keeps Flutter's
own tool in the terminal: [Flutter](docs/flutter.md). **Kotlin Multiplatform**: give it the folder of the iOS app, `iosApp` in most projects, and
install Java first: [Kotlin Multiplatform](docs/kotlin.md).

**A project that XcodeGen makes** has a `project.yml` and no `.xcodeproj`, and needs `xcodegen generate` first, as on a Mac.
[XcodeGen](https://github.com/yonaskolb/XcodeGen) is not a part of these tools. It runs on Linux, and the kit's Swift builds it in a few minutes:

```bash
git clone --depth 1 --branch 2.49.1 https://github.com/yonaskolb/XcodeGen ~/XcodeGen
cd ~/XcodeGen && ~/buildkit-tc/swift/usr/bin/swift build -c release --product xcodegen
mkdir -p ~/.local/bin ~/.local/share/xcodegen
cp .build/release/xcodegen ~/.local/bin/ && cp -r SettingPresets ~/.local/share/xcodegen/
export PATH=~/.local/bin:$PATH         # Ubuntu does this at login, once the folder is there
```

### On the phone

The phone is called `flb` (`--device NAME` takes another one). `flb dev` stays in the terminal until Ctrl-C. A save of a view or a function is on the
phone in about a second, on the page where you are, and `flb` says whether what you see is right: [An edit on the phone](docs/dev.md).
`frostline tap`, `frostline look` and the rest work as with any app ([Getting started](../docs/getting-started.md)). `frostline app list` shows what
`flb` put there, each app under the name of its folder and eight letters and digits, and `frostline app remove NAME` takes one away.
`frostline --device flb down` ends the phone. `--device-type` and `--runtime` choose another iPhone or iOS, as
`frostline up` takes them: `flb dev MyApp --device-type iphone-duo --runtime 27.2-duo`. A later call without them goes on with the phone that is there.

### When a build stops

The errors come first. Below them `flb` says what to do next, where the project or the log shows it: a file that the project leaves out and which of
its pages speaks of it, a library that has no part for the simulator, a program that this machine lacks. Where it knows nothing, it adds nothing. The
line `All it said:` names the whole log.

Where Apple's tools and these disagree, Apple's are right, and it is a fault here: please open an issue with a small project that shows it.

## What works

| | |
|---|---|
| **Projects** | an `.xcodeproj`, also in Xcode 27's new format `project.xcproj`, with its schemes, targets, groups, synchronized folders, `.xcconfig` files, frameworks, app extensions and script phases; an `.xcworkspace` with several of them; a Swift package that makes one program; a folder of `.swift` files with asset catalogs, and other files in `Resources` |
| **Languages** | Swift, C, Objective-C, C++ and Objective-C++, also mixed in one target; Swift that uses C++ libraries (`import CxxStdlib`) |
| **Packages** | local ones and ones from the network, with resources, macros and build plugins |
| **CocoaPods** | version 1.16.2 comes with the tools, and `flb` installs the pods when the Podfile changed. Pods as static libraries and as frameworks, with resource bundles, scripts and ready-made XCFrameworks that have a part for the simulator |
| **React Native, Expo** | bare apps and Expo projects with native modules: [docs/react-native.md](docs/react-native.md) |
| **Flutter** | apps with plugins, and hot reload; `flb` fetches the stable release that the project names, from 2.8 to 3.50.4: [docs/flutter.md](docs/flutter.md) |
| **Kotlin** | 2.1 to 2.5, called from Swift or with a screen in Compose: [docs/kotlin.md](docs/kotlin.md) |
| **Resources** | asset catalogs with app icons, storyboards and xibs, Core Data models, string catalogs, `.strings` and `.stringsdict`; Metal shaders, Core ML models, SceneKit's scenes, SpriteKit's texture atlases and intent definitions: [docs/resources.md](docs/resources.md); how near storyboards come to Xcode's: [docs/storyboards.md](docs/storyboards.md) |
| **Macros** | those of SwiftUI, SwiftData, Foundation, Foundation Models, App Intents, TipKit and previews ([macros/README.md](macros/README.md)), and those of packages |
| **Live edits** | Swift, and JavaScript through Metro: [docs/dev.md](docs/dev.md) |
| **For an iPhone** | an `.ipa` and an `.xcarchive`, signed when you bring a certificate, and a check of either: [docs/iphone.md](docs/iphone.md) |
| **Tests** | unit tests and UI tests, in XCTest and Swift Testing: [docs/tests.md](docs/tests.md) |
| **Scripts and CI** | lines of `xcodebuild` as they are, and an action for GitHub's runners: [docs/xcodebuild.md](docs/xcodebuild.md) |

## What does not work yet

Build such an app with Xcode for now. A phone here starts that build too ([Getting started](../docs/getting-started.md#4-your-app)).

- **Sending an app to Apple.** An `.ipa` for a real iPhone is made, read for mistakes, and signed with a certificate that you bring ([docs/iphone.md](docs/iphone.md)). Making
  certificates and profiles, and the upload, are not done here.
- **These stop the build with a message that says so:** SceneKit's shader caches (`.scncache`), and whatever the compiler for
  storyboards and xibs does not know yet. A storyboard whose names would lie outside the build folder is refused.
- **Some Metal functions are left out**, and every build ends with their names. The app starts without them: [which ones](docs/resources.md#metal).
- **Pods and build plugins whose program exists only for the Mac**, but for SwiftLint, SwiftFormat and the upload of Crashlytics; a `Podfile.lock` that needs a CocoaPods before
  1.14.
- **Pods in a project of the new `project.xcproj` format**: CocoaPods reads only `project.pbxproj`.
  `flb xcodebuild -project MyApp.xcodeproj -convert-project pbxproj` puts that in its place.

## Where things lie

What a build makes lies in `~/.cache/flb` (or `$FLB_CACHE`), and `flb clean PATH` deletes it for one project. With a home folder that is closed to
other accounts it is `/var/tmp/flb-NAME`, because Frostline reads an app where it lies. What a project's scripts print stands in the `.log` files
there, which no other account can read. The compilers keep what they made of the SDK's headers in `~/.cache/buildkit`.

`flb` itself writes nothing into the project. The programs it calls do, as on a Mac:

- `pod install`: `Pods`, `Podfile.lock`, the workspace, and the pods in your `.xcodeproj`
- `expo prebuild`: the folder `ios` when there is none, `package.json` and `app.json`
- Flutter's own tool: `pubspec.lock`, `.dart_tool`, `build`, and in `ios` what a newer Flutter wants to be different
- Gradle: `build`, `.gradle` and `.kotlin`

There are two exceptions, both in what `pod install` and `npm` fetched. For Expo's macros `flb` names Linux programs in the settings in `Pods`. And a
few packages of older React Native and Expo versions have a statement that these compilers do not take: `flb` writes another one that means the same
into the file, and [says so](docs/react-native.md#older-versions).

C++ and Objective-C++ are compiled once for all your projects and kept, 10 GB at most: [Compiled C++ is kept](docs/store.md).

[How it works](docs/how-it-works.md) says what happens in a build and what is in each folder here. `examples/` has small apps to try.

## Licence

The code here is GPL-3.0, like the rest of the repository, unless its folder says otherwise. What comes from others is listed in [NOTICE](NOTICE).
Xcode, iOS and the simulator are trademarks of Apple Inc. This project is not affiliated with Apple.
