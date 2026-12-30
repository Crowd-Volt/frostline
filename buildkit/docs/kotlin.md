# Kotlin Multiplatform

`flb run` takes the folder with the app's `.xcodeproj` or its `Podfile`, as Xcode does: `iosApp` in most projects. The app's script phase starts the
project's own Gradle, and `flb` sees to it that the framework is made here. Both ways to have Kotlin in an app work: the phase that calls
`embedAndSignAppleFrameworkForXcode`, and a Kotlin module that the Podfile names as a pod (`kotlin("native.cocoapods")`). `buildkit/examples/kotlin`
has one app for each, and one whose screen is Compose:

```bash
sudo apt install openjdk-21-jdk-headless       # Gradle runs in Java
flb run buildkit/examples/kotlin/App           # then ComposeApp, then PodApp
```

## Two compilers, one of them unofficial

JetBrains has no Kotlin/Native for arm64 Linux, so a build here takes two compilers. The project's own version of Kotlin compiles the modules: `flb`
fetches JetBrains' distribution for x86-64 Linux, which is mostly Java, and replaces its small native libraries. An **unofficial build** of
Kotlin/Native for arm64 Linux, version 2.4.21, that the company voize publishes on GitHub ([NOTICE](../NOTICE) has the address), brings those
libraries and LLVM, and links the framework.

Everything is fetched once, checked against the sums in `swb/kotlin/pins.json`, and kept in `~/.cache/flb/kotlin`: 670 MB (1.7 GB on the disk) for a
project with Kotlin 2.4.21, and another 210 to 510 MB for each other version. Gradle fetches itself and the project's libraries, as everywhere.

**Kotlin 2.1 to 2.5** works. Older ones compile for iOS on a Mac alone, and a compiler cannot read the libraries of a newer one. `flb` reads the
version in the build files or asks Gradle; `FLB_KOTLIN=X.Y.Z` in the environment says it too. `python3 ~/buildkit-tc/swb/kotlin/pin_version.py X.Y.Z`
adds the sum of a version that was published after these tools.

## How long it takes

Kotlin's own libraries and iOS's come compiled from JetBrains. Those that Gradle fetches are compiled in the first build, once, as Kotlin does on a
Mac: for `ComposeApp` that build takes six minutes instead of two and a half. After it a changed line was on the phone in 23 s in `App` and in 29 s in
`ComposeApp`, on 8 processors.

`FLB_KOTLIN_KEEP=0` leaves this step out. It is also left out where `CI` is set, because such a machine is mostly new for each build, and with
`kotlin.native.cacheKind=none` in the project.

## What to know

- **These stop the build at once, with the reason:** SKIE, Kotlin's export to Swift (`embedSwiftExportForXcode`), and pods or Swift packages that the
  Kotlin code itself calls (`pod("...")` in the module's build file, `swiftPMDependencies`). All of them want Xcode's own tools.
- **C and Objective-C by cinterop work from Kotlin 2.4 on:** headers of the project, of the iOS SDK and of frameworks, C code in the `.def` file,
  static libraries. A library or framework that the project brings along has to be built for the simulator already.
- `flb` links the framework itself, and Gradle's own link step does not run. What a Gradle plugin adds behind that step is therefore not done, and the
  build says which step it was. moko-resources is the exception: its bundles are copied.
- The framework has no debug information. A crash in Kotlin names the function and not the line.
- A project with an Android part needs no Android SDK for its iOS app. Only a build file that itself reads something out of that SDK does, and Gradle
  says so.
- An app with a Compose screen needs `CADisableMinimumFrameDurationOnPhone` in its own `Info.plist`, as in JetBrains' template. Compose stops at
  launch without it, and the build setting `INFOPLIST_KEY_...` of that name does not put it there, with Xcode neither.
- Without a network: `flb fetch PATH` gets the compilers beforehand, but not the libraries that Gradle fetches, so let Gradle run once too. With
  `FLB_KOTLIN_OFFLINE=1` a build asks nothing of the network, and Gradle neither.
- Gradle writes `build`, `.gradle` and `.kotlin` in the project, as on a Mac, and its cache in `~/.gradle`. There `flb` adds one small file,
  `init.d/flb-kotlin.gradle`, which does nothing in a Gradle that you start yourself.
