# For a real iPhone

From 0.6.1. `flb ipa` builds the same project for a real iPhone and puts the app into an `.ipa`. **We have not installed one on a real iPhone yet, and have
not uploaded one to Apple.** If you do, please tell us how it went.

The tools are set up once, then one line builds:

```bash
buildkit/toolchain/setup.sh --iphone-sdk PATH/iPhoneOS.sdk     # once; or --from-xip ~/Xcode.xip --iphone
flb ipa MyApp                                                  # the last line is the path of the .ipa
```

The SDK of an iPhone lies in the same Xcode as that of the simulator, in `Platforms/iPhoneOS.platform/Developer/SDKs`, and [the same
words](../README.md#apples-sdk) are true for it. Setup makes from it what the compilers need, in minutes and 70 MB. Nothing else of Xcode's is used:
what Apple's toolchain links into an app comes here from open sources, LLVM's compiler-rt and Swift's own.

- **The app is signed for nobody.** Its signature is one without a certificate (ad hoc) and says what the entitlements of the project claim, for the
  app and for each extension. **An iPhone installs it only after somebody signed it again** with a certificate and a profile of Apple's:
  [`-exportArchive`](xcodebuild.md#signed-with-your-certificate) does that with yours. A build takes no key, and `flb` asks Apple for nothing.
- `flb ipa` prints what the app and each extension claim. When a feature works in the simulator and not on an iPhone, a missing claim is the first
  thing to look for.
- After the build it reads the `.ipa` again and warns, with the name of the file, about what an iPhone would refuse: a library for the simulator or
  for another processor, a framework that is linked and not in the app, two bundles with one identifier, an app that can ask for the camera, the
  contacts, the place and so on while its `Info.plist` does not say what for, and one that can ask for push messages, the folder of an app group,
  Health, a home or NFC while its entitlements do not claim that.
- The configuration is `Release`, or with `--scheme NAME` the one that the scheme archives with. `--config` names another, `--out` says where the
  `.ipa` goes, a folder or a name that ends in `.ipa`. A React Native or Expo app has its JavaScript inside.
- Everything is for arm64, which every iPhone runs.

## Read a finished file as Apple would

```bash
flb ipa --check MyApp.ipa        # also an .xcarchive or an .app, wherever it was built; nothing is built or sent
flb ipa MyApp --check            # build it, then read it
```

It ends with 1 when it finds a mistake, and prints four lists, each line with the name of the file:

- **What a real iPhone refuses**: the warnings above, a file that was changed after it was signed, an extension whose identifier does not begin with
  that of the app, a storyboard that is not there. In an app that is signed with a certificate also: a profile that is missing, over, or of another
  app, team or certificate, and a claim that it does not give.
- **What Apple's upload is known to refuse**: no icon of 1024 points or one that lets something show through, no launch screen, an iPad's
  orientations, versions and identifiers of the wrong form, an SDK before that of iOS 26, an app for an iOS before 13, code in a place where none
  belongs, a program for more processors than arm64, a call that needs a reason in a [privacy
  manifest](https://developer.apple.com/documentation/bundleresources/privacy-manifest-files) and has none, tables in an `Assets.car` that do not
  agree. The numbers (`ITMS-90717`) are those of Apple's letters, as developers have reported them.
- **What is worth knowing** and no mistake.
- **What it did not look at**, because no file tells it: whether Apple knows the identifier and gave the rights, calls that Apple keeps for itself, what the app does when it runs, and approval by Apple's team.

**No mistake found is not Apple's yes.** Nobody but Apple can give that, and nothing here asks Apple.

## An archive with the names for crash reports

`flb ipa` makes an archive on its way and says where its folder `dSYMs` is. For an archive at a place of your own, and an `.ipa` by the options file
that your project has already, there are [`flb xcodebuild archive` and `-exportArchive`](xcodebuild.md#an-archive-and-an-ipa-of-it).

## What is not there

What `flb build` cannot make for the simulator it cannot make for an iPhone either ([the list](../README.md#what-does-not-work-yet)). Flutter apps,
code in Kotlin and Metal shaders are made for the simulator alone. Two things of Xcode's for older versions of iOS are not there: the mends of Swift's
runtime for iOS 15.0 to 15.3, and the library that some uses of `Span` need before iOS 26; `flb` warns about the second.

`examples/faults` is a project with nineteen small apps. Each has one mistake that a simulator does not show, or not as an iPhone does, and a second
configuration without it. [Its page](../examples/faults/README.md) says which mistake shows at the build, which on a simulated phone, and which only
on an iPhone's own software.
