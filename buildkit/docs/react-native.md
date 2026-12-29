# React Native and Expo

An Expo project that uses only the modules of Expo Go needs no build at all: [Expo Go runs on a phone](../../docs/react-native.md) as it is. `flb` is
for the others, those with a native module that Expo Go does not have, and for bare React Native apps. You need Node, 22.13 or newer for SDK 58 (the
one in Ubuntu's own packages is older), and the project's packages installed (`npm install`, or what the project uses).

```bash
flb dev MyExpoApp      # starts Metro too, and each edit goes to the phone
```

Or by hand, with two terminals:

```bash
# Metro, in the folder of the project; it stays. For bare React Native: npx react-native start --host 127.0.0.1
EXPO_UNSTABLE_BONJOUR=0 NODE_OPTIONS=--dns-result-order=ipv4first npx expo start --localhost
# in another terminal
flb run MyExpoApp
```

The first `flb run` makes the folder `ios` of an Expo project that has none (`expo prebuild`), installs the pods, builds the app and starts it. After
that an edit of JavaScript reaches the phone through Metro by itself. Run `flb run` again after an edit of Swift, Objective-C or C++, or after you
added a native module.

## The launch screen

The templates of React Native and Expo have a storyboard for the page that iOS shows while the app starts, and `flb` does not build storyboards yet.
It stops before the build and prints two lines for your project, like these:

```bash
sed -i '/SplashScreen\.storyboard in Resources/d' ios/MyExpoApp.xcodeproj/project.pbxproj
~/buildkit-tc/swb/bin/PlistBuddy -c 'Delete :UILaunchStoryboardName' -c 'Add :UILaunchScreen dict' ios/MyExpoApp/Info.plist
```

Run them once, and then `flb run` again. The app starts with a plain page in place of that one, and nothing else in it changes. In an Expo project
whose folder `ios` you let `expo prebuild --clean` make anew, they are needed again.

## Good to know

- A **Debug build** takes its JavaScript from Metro. With `--config Release`, or any other configuration that has no `Debug` in its name, the
  JavaScript is **inside the app**, compiled for Hermes, and no Metro is needed. React Native has that compiler for Linux only as a program for
  x86-64, so on arm64 it runs through qemu: `sudo apt install qemu-user-static`. `flb` says so before the build when it is missing.
- For a Debug build `flb run` looks for Metro at port 8081, or where `--metro PORT` says. When none answers it says so and gives the line that starts
  one.
- The first build of a large app takes long: Expo's default template with three more native modules took 9 minutes on 4 processors, and seconds after
  that.
- React Native's own scripts keep what they download in `~/Library/Caches/ReactNative`, as on a Mac. That is some hundred megabytes for each version.

## Older versions

It was tried with new projects of React Native 0.89 and of Expo SDK 58. An Expo project of SDK 54 or older needs its storyboard: its splash screen
ends the app without one. `flb` says so before the build.

Projects of the older ones, and early ones of SDK 58, name package versions with statements that Swift 6.4 or this clang does not take. For four of
those, in fmt, react-native-screens and Expo's own modules, `flb` writes another form that means the same into the file in `Pods` or `node_modules`,
and says so (`swb/pods/repairs.py`). To have such a file as it was, run `npm ci`, or delete the pod's folder in `Pods` and run `pod install`; the next
build with `flb` changes it again. Another package may have one more.

For SDK 57 the first build also makes Expo's macros from their source, in about ten seconds and once for all projects.
