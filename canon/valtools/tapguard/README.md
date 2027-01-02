# TapGuard

A test app and a script for one question: does `frostline tap LABEL`, sent twice on the same button without a pause, press it once too often, or
land on the page that the first tap has just opened?

The app has the same rows in UIKit and in SwiftUI. A press starts something: a page, a sheet or an alert after 0 to 1000 ms, by a delayed call, a task,
a timer, a network answer, another queue, a thread, or the end of an animation; or the button moves, vanishes, or gets another name. The app writes down
every finger and every press, so the count is the app's own.

Build it on a Mac with Xcode, from this folder:

```sh
mkdir -p TapGuard.app && cp app/Info.plist TapGuard.app/
xcrun -sdk iphonesimulator swiftc -parse-as-library -swift-version 5 -target arm64-apple-ios17.0-simulator app/*.swift -o TapGuard.app/TapGuard
```

Then, where Frostline runs:

```sh
python3 tapguard.py speed TapGuard.app                               # ms a tap
python3 tapguard.py safety TapGuard.app out --devices 4 --tries 50   # wrong taps, row by row
```

Two more pages ask what the ledger behind this (`runtime/app-runner/press_ledger.h`) costs the app. Each writes one line to the device's log
(`frostline logs --native --grep tapguard`); compare a device with `FROSTLINE_PRESS_LEDGER=0` in the app's environment:

```sh
frostline device open-url tapguard://uikit/cost/1   # nanoseconds a call, for the kinds of call it watches
frostline device open-url tapguard://uikit/leak/1   # are the app's own timers let go when the app lets go of them?
```

To compare two builds, run both with the same app, rows, tries and devices, in turns, and once more with every CPU busy. A tap that goes wrong only once
in a hundred is missed by 200 tries in 13 of 100 runs.

| column | in how many tries |
|---|---|
| none | the first tap did nothing |
| twice | the button was pressed again |
| new page | a press landed on the page that had come |
| early | a press came while what an earlier one had started was not on the screen yet |
| wrong | another button or list row than the one named |
| double | iOS took the two taps for a double tap, or selected a word |
| refused | the second command said that it did not tap, or that its condition did not hold. Not a fault: most rows end so |

`page-1000` is pressed twice by every build so far: nobody waits a second for a page that may never come. `count` is for `speed`.
