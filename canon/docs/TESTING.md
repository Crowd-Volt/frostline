# Running your XCTest and Swift Testing bundles (`frostline test xctest`)

`frostline test xctest` runs the test bundles Xcode built for the iOS simulator, on Linux, the way
`xcodebuild test-without-building` runs them on a Mac. It writes JUnit XML and a JSON summary with every test.

## Once per machine: your Xcode's XCTest files

Apple's XCTest and Swift Testing runtime files are never in the kit. Copy your Xcode's simulator platform from a Mac
(`Xcode.app/Contents/Developer/Platforms/iPhoneSimulator.platform/Developer`, about 60 MB without the SDKs) and run
(the installer writes the shared store; a first install takes the same flag):

```bash
# on the Mac: the test runtime files only (Library and usr; not the SDKs)
COPYFILE_DISABLE=1 tar --no-xattrs --no-mac-metadata --no-fflags -C "$(xcode-select -p)/Platforms/iPhoneSimulator.platform" \
  -czf xctest-files.tgz Developer/Library Developer/usr
scp xctest-files.tgz you@BOX:/var/tmp/
# on the box
xct=$(mktemp -d) && tar -C "$xct" -xzf /var/tmp/xctest-files.tgz   # a new folder only you can write
sudo bash /opt/frostline/install/install.sh --yes --xctest-platform "$xct/Developer"
```

Any Xcode from 26.6 on works:

- **Xcode 26.6 (17F113)** whose files match the kit's pinned list byte for byte: the "pinned" form.
- **Any other Xcode from 26.6 on** (27.2, or a hosted `macos-26` runner's 26.6): derive reads the Xcode release from
  `XCTest.framework`'s `DTXcode`, takes the platform's test runtime files (`Library/Frameworks/*.framework`, the `XC*` private frameworks, `Library/Xcode/Agents`, the
  `usr/lib` dylibs; not headers, docs or x86_64 interfaces) and makes their receipt on this machine ("derived" form).
  `machine.json` records `derived.additions-xct.xctest = {form, version, build, files}`.
- An older Xcode is refused with its version named. `FROSTLINE_XCT_DERIVED=0` turns the derived form off (26.6 only).
- Running the installer again without `--xctest-platform` (an update) keeps the files of your Xcode in a "derived" form and
  renews Frostline's own files beside them, so a test draws with the same libraries as `frostline up`; passing a
  different platform replaces your Xcode's files.

Bundles built against the 27.2 SDK (deployment target up to iOS 26.5) run on the 26.5 runtime. Run a bundle whose deployment
target is iOS 27 on iOS 27.2: on 26.5 it may start, and fails where it uses something that only iOS 27 has.

## On iOS 27.2 (early)

```bash
frostline test xctest Products/ --runtime 27.2
```

[iOS 27.2](../../docs/compatibility.md#ios-272-early) is set up once beside iOS 26.5. Without `--runtime` tests run on iOS 26.5.
The XCTest files of your Xcode are given once, with `--xctest-platform` as above, and reach every iOS on the machine, whichever
was set up first. An iOS that has none is refused before anything starts, with what to do.

## Hosted bundles (a test host app) and logic bundles

```bash
frostline test xctest Products/                     # the folder with the .xctestrun (hosted or logic)
frostline test xctest --headless Products/          # a logic bundle on an up device (--up starts one)
```

Both read the `.xctestrun`, apply its environment, arguments and skipped tests, and relaunch after a crash or a hang
with the tests not yet run (`--max-iterations`, default 6):

| What happens | What `frostline test xctest` does |
|---|---|
| a test crashes the process | the next launch skips every test that already started; the crashed one counts as `crashed` |
| a test prints nothing for `--test-hang` seconds (default 150) | it is stopped (hosted: the session; headless: the tool's processes by PID), counts as `crashed`, and the run goes on |
| the process dies **outside** a test case (a class's `setUp`/`tearDown`) | that class is skipped and the run goes on; the summary names it in `skipped_classes`, and the run is not `ok` |
| a launch starts no new test (the host crashed before its next test, or the suite never started) | relaunched up to `--no-progress-retries` times in a row (default 2), then the rest is `not run`. Any progress resets the count; `--max-iterations` still bounds the run |

A test's result line may follow text the process wrote without a newline (`…status -1✔ Test x() passed after …`): it is
still counted. A Swift Testing display name may itself contain `"`.

A hosted bundle needs one line in its `.xctestrun`, else nothing loads XCTest into the app and no test starts: under
`TestingEnvironmentVariables`, `DYLD_INSERT_LIBRARIES` =
`__PLATFORMS__/iPhoneSimulator.platform/Developer/usr/lib/libXCTestBundleInject.dylib`. Xcode writes it itself. To a file that
you or a build tool wrote without it, `frostline test xctest` adds it and says so in `note`. It adds nothing when the file inserts
another library, or when a binary of the app names XCTest itself: such an app may start its tests on its own. Only if no
test runs then, `note` names the line.

The phone takes commands while it runs a hosted bundle: `frostline look` shows where a test hangs, and `frostline device …`,
`frostline tap` or a page that shows the phone may change what the test sees. The run says so in `note`, and `done_by_others` in
`summary.json` has each command that changed something, with its time in UTC. Not what was typed, and not what only looked.

A hosted run copies the products into the runtime's state (`frostline-apps/xct-*`). The copy is removed when
the run ends; `--keep-products` keeps it (its path is `products_copy` in `summary.json`).

`--json` prints one line: `run` is the number of tests that ran, `test_dir` the run's folder.

## Several devices, several machines

```bash
frostline test xctest Products/ --devices 4                      # four devices of this machine
frostline test xctest Products/ --shard 2/3                      # the second of three machines
frostline test xctest Products/ --devices 4 --timings last/summary.json
```

- **One test target a run.** When the products have several, name one with `--target AppTests`, here and on one device; without it the run stops and lists them.
  The GitHub action runs each target by itself.
- **What is shared out are test classes**, so a class's `setUp` and `tearDown` run once, as on one device. The longest class is the least a run can take.
- **Who gets what.** With `--timings` (the `summary.json` of an earlier run) by the classes' times, else by their number of tests. A device that is done
  takes what is left. Shards are worked out from the products alone: the same products, N and timings give the same shards on every machine, and `--shard 2/3
  --list` shows one without running it.
- **Swift Testing's tests are shared out one by one**, evenly over all devices and shards: only a running app can list them, so each device asks for its share.
  Without an XCTest that names them (see [Swift Testing](#swift-testing)) they stay together, as the next ones do.
- **What the static list cannot name** (a class whose parent is in a framework or that overrides `defaultTestSuite`) stays together on one
  device, in shard 1. So do two classes of one name in two modules.
- **Nothing is lost quietly.** Each test of the list is held against the results. One that nothing has a result of is `no-result` in the summary and an error in the JUnit
  file, and the run is red. A test that crashed its process is `crashed`, as on one device. When a device ends without leaving results, its classes run once more, and
  the summary says so (`repeated`).
- **Results** are in `--output` (default `frostline-test-<time>`): `junit.xml`, `summary.json`, `summary.txt`, and each part's own files under `parts/`.
  Exit codes are those of one device.
- **How many.** A device starts once the machine has CPU room for it; `--devices` is the most, 8 at the highest. Every device installs the app and has its own data, so
  tests that share an account on a server can now meet each other there.
- **Machines together.** `python3 canon/ci/action/report.py RESULTS --out DIR` makes one report from the `--output` folders of all shards
  ([in GitHub Actions](../../docs/ci.md#a-long-xctest-suite-several-devices-several-machines)). A missing shard is red.
  All machines need the same release of Frostline: 0.6.0 shared Swift Testing's tests out in another way.

Failed tests are not run again by themselves. With `--retry-tests-on-failure` (Xcode's word) those that failed or crashed run again, alone, in a fresh start of the
app, until they pass or have had three runs in all; `--test-iterations N` says another number, 2 to 20. A test that passes then is `flaky`: it does not fail the run, and
it is never counted as passed. `summary.json` has each try with its reason (`tries`), the first failure's picture stays, and the terminal, the summary and the pull
request name it. What no name can run alone stays red. In the action the word is `xctest-iterations`.

The end of the run prints the command that runs them once more, alone, on one device, and the summary
names the device and the part each test ran on:

```bash
frostline test xctest --target=AppTests --only=CartTests/testTotal Products/    # --only CLASS or CLASS/TEST, SUITE or 'SUITE/test(label:)', as often as needed
```

Below it stand the failed tests that no name can run alone: those of two classes that have one name in two modules, and those of Swift Testing when XCTest
does not tell their full names.

## Code coverage

```bash
xcodebuild build-for-testing -enableCodeCoverage YES ...        # on a Mac, or flb xcodebuild on Linux
frostline test xctest Products/ --enable-code-coverage
```

`lcov.info` in the results (`--output`) says how often each line ran; Codecov, Coveralls, `genhtml` and editors read it. `coverage.profdata` beside it is for `llvm-cov`. The
last lines and `summary.json` (`coverage`) have the number of lines with code and how many of them ran.

- The word goes with `--devices`, `--shard` and `--retry-tests-on-failure`: the counts of all devices and tries are added up. Each shard writes its own report.
- The app of a UI test is counted too. So is what ran before a test hung or ended the process.
- The programs of the products are counted, and of the test bundles the one that ran.
- **The report takes LLVM's `llvm-profdata` and `llvm-cov`** on the machine that gives the command, of the version that built the tests or a newer one: on `PATH`, as
  a package names them (`llvm-cov-21`), or in the folder of the build tools (`BKIT_PREFIX`). Without them the tests have their results, a note says what is missing,
  and the counts stay in `parts/*/coverage-*.profraw`.
- Products that were not built for it are refused before a device starts. The counts of one part may take 192 MB; what is more is left out, and `note` says so.

## Files the tests read at their build path

On a Mac the simulator shares the Mac's file system, so tests may read their build or source folders by absolute path:
SwiftPM's `Bundle.module` looks for `<build dir>/<Package>_<Target>.bundle` at the path compiled into the binary, and
some tests read the project's source folder. Inside a Frostline device the host is under `/Volumes/SystemRoot`, so
these reads failed ("could not load resource bundle").

`frostline test xctest` (both modes) shows, read-only, at their own absolute path inside the device:

- the products folder (where the `.xctestrun` is) and the bundle's folder;
- every directory path ending in `.bundle`, `.xctest`, `.framework`, `.app` or `.resources` that is compiled into the
  products' Mach-O files and exists on this machine;
- anything you add with `--same-path DIR` (e.g. a project source folder a test reads), or `--same-path HOST=GUEST`.

The `frostline` command reads each of these as you and the device is shown a copy made when the run starts: a folder you
cannot read is refused, and later changes to your folder do not reach the run. The copies are read-only.

`--same-path-rw` lets the test write in the `--same-path` folders, as a simulator test writes into the Mac's (a snapshot
test recording its references, a harness writing results). Your folders are never changed. The files the run added or
changed come back with its evidence, under `same-path/N/` in the test's folder (`N` counts `--same-path` from 0); the
`--json` answer names it as `same_path_written`. Links, files over 224 MB or 4,096 files in total, and names that cannot
be copied back are left out and listed in `same_path_skipped`. Files the test deletes are not reported. A write into a
`--same-path` folder without this flag fails.

`--no-same-path` turns all of these off, your `--same-path` folders too.

## Which XCTest the runtime holds

`frostline setup --status --json` has an `xctest` object: `{"derived": true, "version": "27.2", "build": "27B49",
"form": "derived", "files": 85}`, or `{"derived": false}` before `install.sh --yes --xctest-platform DIR`.

## One simulator tool: `device spawn`

`frostline device spawn` runs one command-line program built for the iOS simulator to its end on a device that is up, as
`xcrun simctl spawn` does.

```
frostline up settings
frostline device spawn -- /usr/bin/xmllint --version                      # a program of the runtime
frostline device spawn --same-path build/tools -- "$PWD/build/tools/mytool" --version
frostline device spawn --same-path work --same-path-rw --evidence-dir out -- "$PWD/work/mytool" "$PWD/work/in"
frostline device spawn --check                                            # exit 0: a device is ready; 125: none
```

- `PROGRAM` is a path inside the device: a runtime path (`/usr/...`) or a file below a `--same-path` folder. Everything
  after `--` is the program's own.
- `--same-path DIR` (or `HOST=GUEST`, repeatable) shows a copy of your folder at its own absolute path (or at `GUEST`), as
  for [tests](#files-the-tests-read-at-their-build-path). Your folder is never changed. With `--same-path-rw` the program
  may write there; the files it added or changed come back as `DIR/same-path/N/` below `--evidence-dir DIR`, `N` counting
  `--same-path` from 0.
- Name files by absolute path: the program does not start in a folder of yours, so a relative path finds nothing.
- `--env K=V` adds to its environment, `--timeout S` ends it after S seconds (default 1800; 0: never). Its standard
  input is empty.
- What it printed arrives when it has ended: the last 16 MiB of each of stdout and stderr, with the box's secrets removed.
- The exit status is the program's, or 128+N when signal N ended it, 124 after the timeout, 125 when it could not run (no
  device up, a folder that cannot be shown), 126 when `PROGRAM` is no arm64 program, 127 when there is none.
- A device runs up to 8 of these at once; further calls wait for one to end.

## Check the capabilities first

Run `frostline doctor --requires NAMES` before a suite that needs a capability (push, StoreKit, a camera, ...): it exits 12
and names each one this box lacks, with why, instead of the suite failing later. ALPHA-KNOWN-ISSUES.md lists the names.
`frostline up APP --requires NAMES` refuses the launch the same way. Exit 12 is also a launch with no first frame, so a CI
step that must tell them apart reads `--json`: `error` is `unsupported` and `unsupported` lists the names.

## Devices

`frostline device list --json` marks internal runtime devices (such as a background shared-cache build) with
`"internal": true`; every user device has `false`. An unclaimed warm-pool standby has `"standby": true` in every live state
(also `booting` and `launching`, before its state reads `standby`); other rows have no `standby` field. `live` counts standbys
too, so a CI step that waits for an idle box leaves out the rows with `standby: true`. The device of a running test has
`"test": true`; other rows have no `test` field.

A hosted run takes a device. With no `--device`, it runs on the default device, or on a device of its own (`t1`, `t2`, ...)
when any other session is live.

## System services in hosted test runs

An app-hosted test run gets the same share group as an app launch (`sharingd`, LaunchServices and ExtensionKit
discovery, each started on first use). `--variant noshare` turns it off; `--variant services` gives a hosted run the
full services.

## Metal

App-hosted test runs take the same Metal rule as `frostline up APP`: the software Metal layer is on when the host app
embeds Flutter or calls `MTLCreateSystemDefaultDevice`; `--variant indiummetal` forces it and `noindiummetal` turns it
off. Logic bundles (the `xctest` agent) have no Metal device.

## Display rate: `pace30` (opt-in, never the default)

Launches show the display at 60 Hz (`pace60`; `pace120` for 120 Hz). `--variant pace30` shows it at 30 Hz, a density
setting for running more devices on one box. MEASURED (2026-12-13, kit 4.38.36, 8 vCPU box, 1 device looping a 9-step flow, 2+2
runs): box CPU 0.747-0.750 -> 0.651-0.675 cores (-11 %), DisplayHost 0.30 -> 0.24 cores, darlingserver 0.08 -> 0.065,
app unchanged, step times unchanged, 52/52 flows passed.

It trades smoothness for CPU: animations are shown at half rate, and recordings and frame captures are at 30 fps, so
they are not frame-accurate for a 60 Hz app. Parity boards and goldens run at the default 60 Hz and must not use it.
It cannot be combined with `pace60`, `pace120`, `pacediag` or `nopace`.

## Swift Testing

Each test has a row with its full name: class `Shop.Cart`, name `adds(count:)`; a suite in a suite is `Shop.Outer/Inner`, and a test in no suite has its module for
a class. A test with arguments is one row, which failed when one of its cases did. The row says why a test failed or was left out, and where.

- **A test that hangs or ends the app** is `crashed`, and the app starts again for the rest. Swift tests may run side by side: when several were open, those left
  run once more one after the other, and only the one that stops the run again is `crashed`. When none does, the row `(the tests side by side)` says which were open,
  and the run is red.
- **An issue that belongs to no test** (from a detached task) is the row `(outside every test)`, and the run is red.
- **A failed `XCTAssert` in a Swift test** is a warning and no failure, as in Xcode 27: it stands in the test's row (`warnings`).
  Apple's switch for it is `SWIFT_TESTING_XCTEST_INTEROP_MODE` (`limited`, `complete` or `strict`) in the test's environment.
- **A known issue** makes a test `expected_failure`. XCTest does not hand it on, so it is taken from the console by the function's name: a test with a title, or one of
  two with one name, stays `passed` and is named in `known_issues_of`.
- `--only 'Cart/adds(count:)'` runs one test, `--only Cart` a suite, `--only 'alone()'` a test in no suite. A test's name that nothing has makes the run red.

The names come from what XCTest itself reports of each test. An XCTest without such reports is read from its console lines as before: class `SwiftTesting`, the
function's name or its title, no names for `--only`, and a test that hangs ends the run. `FROSTLINE_XCT_SWIFT_NAMES=0` in the test's environment asks for that way.

## UI tests (XCUITest)

Appium: `frostline appium` runs WebDriverAgent for Appium's XCUITest driver ([APPIUM.md](APPIUM.md)).

A UI-test target runs like any other. MEASURED 2026-12-02, on a kit before 4.38.11: a SwiftUI app and its XCUITest built with `xcodebuild
build-for-testing` on a hosted `macos-26` runner (Xcode 26.6) passed 1 of 1 on a hosted `ubuntu-24.04-arm` runner
(2 vCPU) and on a 4-vCPU VM; `frostline test xctest` took 186 to 193 s, of which the test method was 7 s. The first UI test of
a run carries that setup. A complete CI workflow: `canon/ci/examples/ios-on-linux/`.

Build the test products on a Mac (`xcodebuild build-for-testing`) or Linux, then point `frostline test xctest` at the
products directory and its `.xctestrun`:

```sh
frostline test xctest path/to/Products --xctestrun path/to/Products/MyApp_UITests.xctestrun --json
```

No extra flag is needed. A target is a UI test target when its `.xctestrun` entry has `IsUITestBundle` and
`UITargetAppPath` (Xcode writes both). Frostline copies the app under test alongside the runner, hosts `testmanagerd`
and the accessibility servers, routes HID touches/keys/Home presses, and handles system alerts.

- Each session of a run ends at its `--minutes` (default 10, up to 1440). Split long suites with
  `--max-tests-per-session N` or `--max-tests-per-session auto`.
- `--clear-state` erases app data and keychain items before the run (`--keep-keychain` keeps the keychain).
- The app under test has the motion sensors that an app has after `frostline up`: a phone that lies still. While it runs,
  `frostline device motion`, `device camera` and `device shake` go to it, not to the test's runner; between two launches of
  the app they answer `gone`. What they set lasts as long as that launch of the app.
- The app under test asks the person as on a Mac: for the camera, the microphone, photos, speech, motion, contacts, calendars,
  reminders, notifications, location. The question belongs to `com.apple.springboard`: `springboard.buttons["Allow"].tap()`
  answers it, a monitor from `addUIInterruptionMonitor` is called at the next touch on the app, and without either XCTest's own
  handler declines it at that touch. A test that never touches anything leaves the question on the screen. (Up to 0.4.0 the
  camera, the microphone, photos, speech and motion were declined in a UI test without a question;
  `--variant notccprompt` still does that, for contacts, calendars and reminders too.)
- Every basic call is tried on a phone at each release by the 53 small tests of `buildkit/examples/basics` (taps with one and two fingers, swipes, pinches,
  typing, pickers, alerts, the home button, dark mode, screenshots and the like). What does not work yet stands in the list at the top of its `check.py`.
- XCTest's own picture at every step of a UI test is off: nothing here reads it, and without it a test of 15 taps took 9.1 s instead of 12.3 s. `XCUIScreen`,
  `app.screenshot()` and the picture of a failed test are not touched. `-DisableDiagnosticScreenshots NO` among the target's launch arguments turns it on.
- A UI test that fails leaves what was on the screen at its first failure, before its `tearDown`: `failed-CLASS.TEST.png` and, with the name and place of
  every element, `failed-CLASS.TEST.txt`, in the run's folder (`test_dir`). `summary.json` names them in the test's row (`picture`, `elements`), and the answer
  those of the first failed test. A test that hangs or ends its own process leaves the last picture that the phone drew, without the elements. At most 50 tests of one
  launch, 16 MB a picture and 64 MB a run (`--devices N`: of each part); `note` says how many tests have none. A picture shows what the screen showed. A
  password field shows dots, and for a moment the character typed last; a password in a plain field is readable in both files.
- Variant tokens: `notestmanagerd` leaves the test daemons out; `noaxserver` leaves the accessibility servers out.
  `logs.testmanagerd` mirrors `testmanagerd` stderr to `frames/testmanagerd.stderr`; `logs.axsystemwide` does the same
  for the system-wide accessibility server.
- Environment switches: `FROSTLINE_IOHID_INJECTOR=0` keeps `testmanagerd` off the HID event system;
  `FROSTLINE_HOST_HOME=0` keeps the scene in the foreground on a Home press; `FROSTLINE_UITEST_AX_SEED=0` (also for
  `frostline up`) writes no accessibility switch at launch: a UI test run then starts with accessibility off, and a plain
  `up` keeps whatever the device saved. By default `up` writes the switch off in the device user's preferences only (a
  managed value would outrank the app's own switch-on) and the app starts its accessibility runtime
  right after the first frame (the image loads on a background thread), so neither the launch nor the first screen read
  carries the AccessibilityBundles load.
