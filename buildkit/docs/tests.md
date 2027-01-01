# Tests

```bash
flb test MyApp                                  # every test
flb test MyApp --only CartTests/testEmpty       # these alone; also TARGET, TARGET/SUITE, TARGET/SUITE/TEST, or the name of a suite or of a test
flb test MyApp --skip MyAppUITests --junit out.xml
flb test MyApp --list                           # their names; this needs no phone
```

`flb test` builds the tests, runs them on a phone of their own (`--device`, by itself `flb-test`) and ends that phone. It takes tests that run inside
of an app, tests without an app, UI tests, and the tests of a Swift package, in XCTest and in Swift Testing; `buildkit/examples/checklist` is a small
app that has all of them. The app and its tests share one build with `flb run`: after one of them the other compiles only what is new. The first thing
that `flb test` prints is what went wrong, in the form that editors and agents read:

```text
/src/MyApp/CartTests/CartTests.swift:10: error: CartTests/CartTests/testTotal: XCTAssertEqual failed: ("3") is not equal to ("2")
/src/MyApp/MyAppUITests/BuyTests.swift:13: error: MyAppUITests/BuyTests/testBuys: Failed to tap "Buy" Button: No matches found for ...
  after the step: Tap "Buy" Button
  the screen at that moment: /src/cache/flb/MyApp-1c2d3e4f/tests/results/MyAppUITests/pictures/BuyTests.testBuys-1.png

passed   CartTests/CartTests/testEmpty (0.002 s)
failed   CartTests/CartTests/testTotal (0.191 s)
failed   MyAppUITests/BuyTests/testBuys (8.050 s)
3 tests: 1 passed, 2 failed, in 52.3 s
```

`--device-type` and `--runtime` say on which iPhone and which iOS the tests run, as `frostline up` takes them. A UI test that folds the
[iPhone Duo](../../docs/compatibility.md#iphone-duo) with Xcode's own words needs that phone:

```bash
flb test MyApp --only MyAppUITests --device-type iphone-duo-closed --runtime 27.2-duo
```

Beside each picture lies a text file with every element that the screen had, by name and place. A test that ends the app or hangs is named too, and
those after it run all the same.

| Exit status | |
|---|---|
| 0 | every test that was chosen has a result, and none failed |
| 1 | a test failed, ended the program or hung, or the code does not compile |
| 3 | nothing is proved: no test has that name, a test has no result, there is no phone, or the XCTest files are missing |

## Which tests run

In a project a scheme says which tests run, in which configuration and with which variables and arguments. `flb` takes the one that is named as the
project, or else the one that tests the most; `--scheme` and `--plan` name another scheme or test plan. Of a test plan with several configurations the
first one that is switched on is taken, and each test runs once. A project whose schemes test nothing runs all its tests in Debug, or those of its
Swift packages when it has none of its own, with the versions of other packages that the project's lock file names.

The tests of a Flutter app lie in `ios/RunnerTests`; those written in Dart are `flutter test`. A React Native app takes its JavaScript from Metro at
port 8081 in its tests too, so start Metro first when they look at what is on the screen.

After tests without an app Frostline keeps an empty phone ready under that name, as it does after other phones (about 300 MB of memory). The next ones
begin sooner with it; `frostline --device flb-test down` ends it.

Code coverage takes two steps: `flb xcodebuild build-for-testing ... -enableCodeCoverage YES` makes products that count their lines, and
`frostline test xctest Products/ --enable-code-coverage` runs them and writes `lcov.info` ([code coverage](../../canon/docs/TESTING.md#code-coverage)). `flb test` counts nothing.

## Build once, test many times

`flb test` builds and runs on one machine. To build on one and test on others, make test products, the folder that Xcode makes for that too:

```bash
flb xcodebuild build-for-testing -scheme MyApp -sdk iphonesimulator -derivedDataPath build
tar -C build/Build -cf products.tar Products
```

A machine that has Frostline, and neither these tools nor the sources, unpacks it anywhere and runs one test target at a time:

```bash
frostline test xctest Products --target MyAppTests --junit out.xml
frostline test xctest Products --target MyAppUITests --junit ui.xml
```

Where the build tools are too, `flb xcodebuild test-without-building -xctestrun FILE` runs all of them, with the output of `flb test`. In a workflow of
GitHub Actions the [test action](../../docs/ci.md#build-once-on-linux-test-on-several-runners) does it.

- **Pack it with `tar`.** Uploading files one by one can take away the right to run them.
- **Several test plans** make several `.xctestrun` files. Name the one that you mean: `--xctestrun Products/MyApp_Smoke_iphonesimulator27.3-arm64.xctestrun`.
- **A test in a suite inside of another suite**, `Outer/Inner/test()`, that a plan or the line chooses or leaves out: `test-without-building` does so,
  `frostline test xctest` does not find it by that name. The build warns.
- **Tests that read files beside their own source**, by `#filePath` as snapshot tests do, do not find them elsewhere, on a Mac either. The build names such
  targets. Put those files into the test bundle as resources, or show the folder on the phone with `frostline test xctest --same-path FOLDER`.
- **The products hold files of Apple's.** The runner app of a UI test target is Xcode's own, with XCTest in it. Keep them out of a public repository's
  artifacts and caches, as [ci.md](../../docs/ci.md#build-once-on-linux-test-on-several-runners) shows.

## The XCTest files

XCTest and Swift Testing come from the same Xcode as [the SDK](../README.md#apples-sdk), under the same agreement, and you bring them yourself. With
`--from-xip` setup takes them out of the file together with the SDK. With `--sdk`, copy the folders `Library` and `usr` from
`Xcode.app/Contents/Developer/Platforms/iPhoneSimulator.platform/Developer` too, and name the folder that holds them:

```bash
buildkit/toolchain/setup.sh --sdk ~/iPhoneSimulator.sdk --tests ~/Developer
```

The phone needs them as well, once, from a place that every account can read:

```bash
sudo cp -r ~/buildkit-tc-sdk/tests /var/tmp/xctest      # or ~/Developer
sudo bash /opt/frostline/install/install.sh --yes --xctest-platform /var/tmp/xctest
```
