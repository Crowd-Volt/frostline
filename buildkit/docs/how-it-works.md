# How it works

`flb` finds the app target and gives the project to [swift-build](https://github.com/swiftlang/swift-build), the open engine that Xcode builds with.
The engine then calls Swift's open compilers, LLVM's linker and, where it would call a tool of Xcode's, a program of ours or another open one.

| Folder of `buildkit/` | What is in it |
|---|---|
| `flb` | the command |
| `swb/commands/` | the commands that have a file of their own; `flb` takes every file there with a function `add` |
| `action.yml`, `ci/` | the build on a runner of GitHub Actions, and its steps |
| `toolchain/` | `setup.sh`, the versions and sums of all downloads, and what the compilers need to find a simulator SDK on Linux |
| `swb/` | `kinds.py` and `ahead.py` look at a project before the build, `workspace.py`, `project.py` and `packages.py` turn a project and its packages into what the engine reads, `build.py` runs the engine, `listen.py` tells you what it said, and `advice.py` and `not_there.py` what to do next when it stopped |
| `swb/schemes.py`, `swb/xcproj.py`, `swb/xcodeline.py` | what a scheme builds, Xcode 27's format for a project, and the words of `xcodebuild` |
| `swb/test*.py`, `swb/testing/` | `testplan.py` reads what a scheme and a test plan say, `testlist.py` finds the names of the tests, `testrun.py` runs them on a phone |
| `swb/bin/` | the tools that a build calls under the names they have on a Mac: `actool`, `codesign`, `xcrun`, `PlistBuddy` and others |
| `swb/script-bin/` | a Mac's `sh`, `cp` and a few others, for the scripts of a build and of a pod |
| `swb/pods/` | what CocoaPods, and the Podfiles and npm packages that it runs, take from a Mac |
| `swb/flutter/` | which Flutter an app needs, how it gets here with the right sums, and what `flutter build ios` does before it calls Xcode |
| `swb/store.py` | the store of compiled C++ |
| `swb/live/` | live edits: what a save changes (`livediff/`), the patch and its way into the app (`engine.py`, `door.py`, `app/`), and what Metro and React say of a save of JavaScript |
| `metal/` | the compiler for Metal shaders: how it is built from `runtime/indium-metal`, and what is added to it |
| `swb/metal/`, `swb/intents/`, `swb/appintents/` | shaders into a library, the classes of an intent definition, the description of App Intents |
| `swb/coreml/`, `swb/scenekit/`, `swb/onphone.py` | models and scenes, and how a program runs on a phone during a build |
| `swb/kotlin/` | the compilers for Kotlin, and what makes the framework of a Kotlin module in place of Xcode and Gradle |
| `swb/patches/` | our changes to swift-build and swift-driver, one subject in each file |
| `macros/` | macro plugins for SwiftUI, SwiftData, Foundation, Foundation Models, TipKit and previews |
| `assets/` | our changes to accord, the compiler for asset catalogs |
| `fl-ibtool/` | storyboards, xibs and Core Data models, from SweetPad's source |
| `tests/` | tests that need neither a phone nor Apple's SDK: `python3 -m unittest discover -s buildkit/tests` |

## The examples

| Folder | An Xcode project |
|---|---|
| `examples/counter/` | that uses most of what a plain Swift project has; setup builds it at the end |
| `examples/pages/` | with storyboards and a Core Data model |
| `examples/pods/` | with a Podfile and a pod of its own |
| `examples/stamp/` | in the new format, whose schemes write a source file before the build and a record after it |
| `examples/checklist/` | with tests of every kind |
| `examples/basics/` | with one small UI test for each basic call of XCUITest, and `check.py`, which says on phones which of them work |
| `examples/tiles/` | with shaders, a model, scenes and intents; `python3 make-files.py` writes its models and pictures first |
| `examples/clippings/` | in UIKit with a share extension; the two meet in the folder of an app group |
| `examples/faults/` | with nineteen small apps that have one mistake each, and `table.py`, which says on which phone it shows |
| `examples/kotlin/` | three with code in Kotlin: called from SwiftUI, a screen in Compose, a pod |

## Two apps with one file name

`flb run` gives Frostline a copy of the app under the name of the project's folder and eight letters and digits, so that two projects whose apps have
the same file name do not take each other's place.
