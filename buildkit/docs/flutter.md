# Flutter

`flb run` takes the folder of a Flutter app, the one with `pubspec.yaml` and `ios` in it. An edit is on the phone after the next `flb run`, which
takes some seconds.

With `flb run --hot` Flutter's own tool stays in the terminal: `r` puts the saved edits into the app while it runs, and the app keeps its state. `q`
ends the app and its phone. If the terminal was killed, `frostline --device flb down` does. `R` starts the Dart code anew, and does not always go
through yet: when Flutter then says `Try again after fixing the above error(s)` and shows none, press it again, or end with `q` and run the command
anew. After an `R` an app of Flutter 3.24 or older is drawn as it should be, but `frostline tap` finds no words in it until the next `flb run`, and
now and then a tap ends it.

## Which Flutter

You need no Flutter for this, and one of your own is neither used nor changed. `flb` finds out which release the project was made with and fetches
that one, once, into `~/.cache/flb/flutter`: Flutter from its repository on GitHub, Dart and the engine from Google's storage, where every Flutter
gets them. That is 2 GB for each release, and a folder that no project needs any more can be deleted. The Dart packages of the project come from
pub.dev, as `pubspec.lock` names them, and so do those of Flutter's own tool.

`flb` first says which release it takes and why. It is the one that the project names (`.fvmrc`, `flutter:` in `pubspec.yaml`, a submodule), else the
one whose versions stand in `pubspec.lock`, and of that line the release that the repository's own GitHub workflows take, or the newest. Without all of
these it is a guess, and `flb` calls it one: `--flutter X.Y.Z` names another.

The commit of each release and the sums of its archives stand in `swb/flutter/releases.json`, for all stable releases from 2.8 to 3.50.4. It was tried
with new projects of 3.50.4, and not with every other one. `python3 ~/buildkit-tc/swb/flutter/pin_release.py X.Y.Z` adds a newer one to the installed
tools; after an update of the tools that does not have it, run it again.

## Good to know

- Only a **Debug app** is made. Flutter itself makes no other one for a simulator, on a Mac too.
- Plugins can come as Swift packages or as pods, in Swift, Objective-C and C, with FFI and with build hooks. For one that builds Rust you need
  `rustup` and its target `aarch64-apple-ios-sim`; without them `flb` says so.
- Many projects leave out the Dart files that a generator makes (`*.g.dart`, `*.freezed.dart`). `flb` stops before the build when the app needs one
  that is not there, and prints the project's own command that makes it.
- `--entry lib/main_dev.dart` begins the app with another file than `lib/main.dart`.
- `--flavor NAME` builds a flavor, as in `flutter run --flavor NAME`.
- What the app prints (`print`, `debugPrint`) is in `frostline logs --native` when it was started with `--hot`, not with `flb run` alone.
- Flutter's own tool changes the project as it does on a Mac: `pubspec.lock`, `.dart_tool`, `build`, `ios/Flutter`, a `Podfile` when a plugin needs
  one, and in the Xcode project what a newer Flutter wants to be different there.
- A new app needs Flutter itself: `git clone --depth 1 --branch 3.50.4 https://github.com/flutter/flutter ~/flutter`, then
  `~/flutter/bin/flutter create my_app`.
- While `--hot` runs, the app's Dart VM listens on a port of this machine. It answers only to somebody who knows a secret word, which the app makes at
  each start and `flb` reads in the app's log. No other account sees that word. For the same reason Flutter's DevTools do not start with it: the words
  of their command would show it to every account.
