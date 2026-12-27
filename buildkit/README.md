# buildkit: build iOS simulator apps on Linux

`flb` builds an app for the iOS simulator on an arm64 Linux machine, without a Mac, and starts it on a Frostline phone.

```bash
flb new Hello          # a small SwiftUI app
flb run Hello          # build it and show it on a phone; run it again after each edit
flb build MyApp        # an Xcode project of yours; the last line is the path of the .app
```

`flb run` gives Frostline a copy of the app under the project's name with eight letters and digits after it, so that two projects whose apps have the same file
name do not take each other's place. `frostline app list` shows them, and `frostline app remove NAME` takes one away.

This is the first part of a larger set of tools, and it is alpha software. It builds plain Swift and Xcode projects. What it cannot build yet stands
[below](#what-works-and-what-does-not-yet).

**Build only projects you trust.** A build runs the project's own scripts, macros, package plugins and package manifests, and those of the packages it
fetches, with your rights and without a sandbox.

## Install

You need an arm64 Linux machine with Ubuntu 24.04, 4 processors, 16 GB of memory and 40 GB of free disk, and a copy of
[Apple's SDK](#apples-sdk). For `flb run` you also need [Frostline](../README.md#quickstart), which asks for 45 GB
more.

Clone this repository with `git`, and in its folder:

```bash
buildkit/toolchain/setup.sh --from-xip ~/Xcode.xip
export PATH=~/buildkit-tc/bin:$PATH
```

Setup installs the Ubuntu packages it needs with `sudo` (`--no-apt` only names them) and puts the rest into one folder, `~/buildkit-tc` (`--prefix DIR`
takes another one), with the SDK beside it in `~/buildkit-tc-sdk`. It fetches Swift, LLVM's tools and a signing tool, each checked against a
sum in `toolchain/versions.env`. The engine, the compiler for asset catalogs, the macro plugins and a few helper functions of clang it compiles from
source, at the versions pinned in this folder and with its patches. That takes about 20 minutes on 4 processors. Run it again after an update,
without `--from-xip`: it builds again only what changed.

To remove the tools, delete `~/buildkit-tc*`, `~/.cache/buildkit` and `~/.cache/flb` (or `/var/tmp/flb-NAME`, [see below](#how-it-works)). SwiftPM's own
folders, `~/.cache/org.swift.swiftpm` and `~/.swiftpm`, may belong to other projects of yours too.

### Apple's SDK

An app for the simulator is compiled against Apple's iOS simulator SDK, which is part of Xcode. **It is not in this repository, and nothing here downloads
it.** You bring your own copy, in one of two ways:

- `--from-xip Xcode.xip`: the file you downloaded from [Apple's developer site](https://developer.apple.com/download/all/) yourself. Setup takes the
  simulator SDK out of it, into `~/buildkit-tc-sdk`. It checks the sums inside the file; Apple's own signature on it is not checked.
  **Not yet tried with a file straight from Apple**, only with archives in that form that we packed ourselves, one of them with the whole SDK. If it stops
  at yours, take the second way, and please open an issue.
- `--sdk iPhoneSimulator.sdk`: the folder, copied from a Mac of yours. It lies in
  `Xcode.app/Contents/Developer/Platforms/iPhoneSimulator.platform/Developer/SDKs`.

**Apple's agreement for Xcode and its SDKs allows them on Apple computers only.** Using the SDK on Linux is your own decision, and so is what your use
of it means. Setup says this once and asks before it goes on (`--accept-sdk-notice` answers for a script). The SDK and everything that is made from
it stay on your machine.

The tools were tried with the SDK of Xcode 27.3; setup takes that of 27.2 too. An app that has an older deployment target runs on older versions of iOS
as usual.

### A project that XcodeGen makes

A folder with a `project.yml` and no `.xcodeproj` needs `xcodegen generate` first, as on a Mac. [XcodeGen](https://github.com/yonaskolb/XcodeGen) is not a
part of these tools. It runs on Linux, and the kit's Swift builds it from its source in a few minutes:

```bash
git clone --depth 1 --branch 2.49.1 https://github.com/yonaskolb/XcodeGen ~/XcodeGen
cd ~/XcodeGen && ~/buildkit-tc/swift/usr/bin/swift build -c release --product xcodegen
mkdir -p ~/.local/bin ~/.local/share/xcodegen
cp .build/release/xcodegen ~/.local/bin/ && cp -r SettingPresets ~/.local/share/xcodegen/
```

Ubuntu puts `~/.local/bin` on the `PATH` at login, and only when the folder is there. If it is new, `export PATH=~/.local/bin:$PATH` finds `xcodegen` now.
With `--static-swift-stdlib` it would stop at many projects while it writes their Info.plist.

## What works, and what does not yet

| | |
|---|---|
| **Projects** | an `.xcodeproj` with its targets, groups, synchronized folders, `.xcconfig` files, frameworks, app extensions and script phases; a Swift package that makes one program; a folder of `.swift` files with asset catalogs, and other files in `Resources` |
| **Languages** | Swift, C, Objective-C, C++ and Objective-C++, also mixed in one target |
| **Packages** | local ones and ones from the network, with resources, macros and build plugins |
| **Resources** | asset catalogs with app icons, string catalogs, `.strings` and `.stringsdict` |
| **Macros** | those of SwiftUI, SwiftData, Foundation, Foundation Models, TipKit and previews ([macros/README.md](macros/README.md)), and those of packages |

These stop the build with a message that says so: storyboards and xibs, also one that is only the launch screen (`UILaunchScreen` in the Info.plist does
the same without one), Core Data models, Core ML models, Metal shaders, SceneKit's `.scnassets` folders, intent definition files and texture atlases. Build
such an app with Xcode for now. A phone here starts that build too ([Getting started](../docs/getting-started.md#4-your-app)).

**Apps of React Native, Expo and Flutter cannot be built with this part of the tools.** They need workspaces and CocoaPods, and the template of each of the
three puts a storyboard for the launch screen into every new project. `flb` says so when you give it one of them. An app in Swift is not affected, unless it has
a storyboard itself: a new project of Xcode with SwiftUI has none.

These are not there yet: workspaces and CocoaPods; Kotlin; projects in the new `project.xcproj` format; Swift that imports C++ libraries (`import Cxx`);
build plugins whose program exists only for the Mac; ready-made frameworks that are included by a name in another case; tests; builds for a real iPhone and
for the App Store; a view with a `@State` that is declared inside of a `#Preview`. App Intents are compiled, but their metadata is not written, so
Shortcuts and Siri do not see them.

Where Apple's tools and these disagree, Apple's are right, and it is a fault here: please report it with a small project that shows it.

### When a build stops

The errors come first. Below them `flb` says what to do next, where the project or the log shows it: a file that the project leaves out and which of its pages
speaks of it, a library that has no part for the simulator, a program that this machine lacks. Where it knows nothing, it adds nothing.

- `flb` builds the configuration `Debug`. When a project has none, it takes the one in which the project's scheme starts the app, and says so; `--config NAME`
  takes another one.
- An app that is made for a newer iOS than the phone's does not start there, nor does one whose project names no iOS: that one is made for the SDK's. `flb run`
  says so before it builds. `--ios 26.5` builds the app for that one and changes nothing in the project; where the code needs the newer iOS, the compiler
  stops. A Swift package that is an app itself names its iOS in `Package.swift`, and only there it can be changed.
- A file with very large tables in it can need more memory than the machine has. `--jobs 1` lets one compiler run at a time.

## How it works

`flb` finds the app target and gives the project to [swift-build](https://github.com/swiftlang/swift-build), the open engine that Xcode builds with. The
engine then calls Swift's open compilers, LLVM's linker and, where it would call a tool of Xcode's, a program of ours or another open one.

| Folder | What is in it |
|---|---|
| `flb` | the command |
| `toolchain/` | `setup.sh`, the versions and sums of all downloads, and what the compilers need to find a simulator SDK on Linux |
| `swb/` | `ahead.py` looks at a project before the build, `project.py` and `packages.py` turn a project and its packages into what the engine reads, `build.py` runs it, `listen.py` tells you what it said, and `advice.py` what to do next when it stopped |
| `swb/bin/` | the tools that a build calls under the names they have on a Mac: `actool`, `codesign`, `xcrun`, `PlistBuddy` and others |
| `swb/patches/` | our changes to swift-build and swift-driver, one subject in each file |
| `macros/` | macro plugins for SwiftUI, SwiftData, Foundation, Foundation Models, TipKit and previews |
| `assets/` | our changes to accord, the compiler for asset catalogs |
| `examples/counter/` | an Xcode project that uses most of the above; setup builds it at the end |
| `tests/` | tests that need neither a phone nor Apple's SDK: `python3 -m unittest discover -s buildkit/tests` |

What a build makes lies in `~/.cache/flb` (or `$FLB_CACHE`), nothing in the project. `flb clean PATH` deletes it for one project. Frostline
reads an app where it lies, so with a home folder that is closed to other accounts `flb` uses `/var/tmp/flb-NAME` instead. What a project's scripts
print stands in the `build.log` there, which other accounts of the machine can read. The compilers keep what they made of the SDK's headers in
`~/.cache/buildkit`, and SwiftPM keeps the packages it fetched in its own cache in your home folder.

## Licence

The code here is GPL-3.0, like the rest of the repository, unless its folder says otherwise. What comes from others is listed in [NOTICE](NOTICE).
Xcode, iOS and the simulator are trademarks of Apple Inc. This project is not affiliated with Apple.
