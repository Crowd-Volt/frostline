# For a real iPhone

`flb ipa` builds the same project for a real iPhone and puts the app into an `.ipa`:

```bash
buildkit/toolchain/setup.sh --iphone-sdk PATH/iPhoneOS.sdk     # once; or --from-xip ~/Xcode.xip --iphone
flb ipa MyApp                                                  # the last line is the path of the .ipa
```

The SDK of an iPhone lies in the same Xcode as that of the simulator, in `Platforms/iPhoneOS.platform/Developer/SDKs`, and
[the same words](../README.md#apples-sdk) are true for it. Setup makes from it what the compilers need, in minutes and 70 MB. Nothing else of Xcode's is
used: what Apple's toolchain links into an app comes here from open sources, LLVM's compiler-rt and Swift's own.

- **The app is signed for nobody.** Its signature is one without a certificate (ad hoc) and says what the entitlements of the project claim, for the app and for
  each extension. **An iPhone installs it only after somebody signed it again** with a certificate and a profile of Apple's. `flb` asks Apple for nothing and takes no key.
- `flb ipa` prints what the app and each extension claim. When a feature works in the simulator and not on an iPhone, a missing claim is the first thing to look for.
- After the build it reads every program in the app, and warns, with the name of the file, about what an iPhone would refuse: a library for the simulator or for
  another processor, a framework that is linked and not in the app, two bundles with one identifier, an app that can ask for the camera, the contacts,
  the place and so on while its `Info.plist` does not say what for, and one that can ask for push messages, the folder of an app group, Health, a home or NFC
  while its entitlements do not claim that.
- The configuration is `Release`, or with `--scheme NAME` the one that the scheme archives with. `--config` names another, `--out` says where the `.ipa` goes, a folder or a name that ends in `.ipa`. A
  React Native or Expo app has its JavaScript inside.
- Everything is for arm64, which every iPhone runs.

What `flb build` cannot make for the simulator it cannot make for an iPhone either ([the list](../README.md#what-does-not-work-yet)). Flutter apps, code in Kotlin and Metal shaders are made for the simulator alone. Two
things of Xcode's for older versions of iOS are not there: the mends of Swift's runtime for iOS 15.0 to 15.3, and the library that some uses of `Span` need
before iOS 26; `flb` warns about the second.

`examples/faults` is a project with nineteen small apps. Each has one mistake that a simulator does not show, or not as an iPhone does, and a second
configuration without it. [Its page](../examples/faults/README.md) says which mistake shows at the build, which on a simulated phone, and which only on an iPhone's own software.
