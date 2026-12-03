# Running your XCTest and Swift Testing bundles (`frostline test xctest`)

`frostline test xctest` runs the test bundles Xcode (or `flb test`) built for the iOS simulator, on Linux, the way
`xcodebuild test-without-building` runs them on a Mac. It writes JUnit XML and a JSON summary with every test.

## Once per machine: your Xcode's XCTest files

Apple's XCTest and Swift Testing runtime files are never in the kit. Copy your Xcode's simulator platform from a Mac
(`Xcode.app/Contents/Developer/Platforms/iPhoneSimulator.platform/Developer`, about 60 MB without the SDKs) and run:

```bash
frostline setup --derive --xctest-platform /path/to/iPhoneSimulator.platform/Developer
```

Any Xcode from 26.6 on works (lab 3 v58):

- **Xcode 26.6 (17F113)**: its files match the kit's pinned list byte for byte ("pinned" form).
- **Xcode 27.x and later** (e.g. 27.2, 27B49 XCTest): derive reads the platform's `XCTest.framework` version, takes its
  test runtime files (`Library/Frameworks/*.framework`, the `XC*` private frameworks, `Library/Xcode/Agents`, the
  `usr/lib` dylibs; not headers, docs or x86_64 interfaces) and makes their receipt on this machine ("derived" form).
  `machine.json` records `derived.additions-xct.xctest = {form, version, build, files}`.
- An older Xcode is refused with its version named. `FROSTLINE_XCT_DERIVED=0` turns the derived form off (26.6 only).
- Re-running `setup --derive` without `--xctest-platform` keeps whichever form you derived last; passing a different
  platform replaces it.

Bundles built against the 27.2 SDK (deployment target up to iOS 26.5) run on the 26.5 runtime. A bundle whose deployment
target is iOS 27 cannot run on this runtime at all (dyld refuses it).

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
| a test prints nothing for `--test-hang` seconds (default 150) | it is stopped (hosted: the session; headless: the tool's processes by PID), counts as `crashed`, and the run goes on (headless since v58) |
| the process dies **outside** a test case (a class's `setUp`/`tearDown`) | that class is skipped and the run goes on (v58); the summary names it in `skipped_classes`, and the run is not `ok` |
| a launch starts no new test (the host crashed before its next test, or the suite never started) | relaunched up to `--no-progress-retries` times in a row (default 2; v62, it used to end the run), then the rest is `not run`. Any progress resets the count; `--max-iterations` still bounds the run |

A test's result line may follow text the process wrote without a newline (`…status -1✔ Test x() passed after …`): it is
still counted (v62). A Swift Testing display name may itself contain `"`.

A hosted run copies the products into the runtime's state (`frostline-apps/xct-*`). Since v62 the copy is removed when
the run ends; `--keep-products` keeps it (its path is `products_copy` in `summary.json`).

`--json` prints one line: `run` is the number of tests that ran, `test_dir` the run's folder (v58; `run` used to be
overwritten by the folder).

## Files the tests read at their build path

On a Mac the simulator shares the Mac's file system, so tests may read their build or source folders by absolute path:
SwiftPM's `Bundle.module` looks for `<build dir>/<Package>_<Target>.bundle` at the path compiled into the binary, and
some tests read the project's source folder. Inside a Frostline device the host is under `/Volumes/SystemRoot`, so
these reads failed ("could not load resource bundle").

Since v58 `frostline test xctest` (both modes) shows, read-only, at their own absolute path inside the device:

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

`frostline setup --status --json` has an `xctest` object (v62): `{"derived": true, "version": "27.2", "build": "27B49",
"form": "derived", "files": 85}`, or `{"derived": false}` before `setup --derive --xctest-platform DIR`.

## Devices

`frostline device list --json` marks the runtime's own device (the background shared-cache build, `bgcache`) with
`"internal": true` (v62); every other device has `false`.

A hosted run takes a device. With no `--device`, it runs on the default device, or on a device of its own (`t1`, `t2`, ...)
when any other session is live (an exec-host device, another app); it used to be refused ("busy").

## System services in hosted test runs

An app-hosted test run gets the same share group as an app launch (sharingd, the LaunchServices half and ExtensionKit
discovery, each started on first use; lab 3 v58). Without it a test that reaches ExtensionKit (an activity sheet, a share
sheet) killed the host app with `Could not cast value of type '_NSXPCDistantObject' to
'ExtensionFoundation._EXDiscoveryServiceProtocol'`: that was NetNewsWire's "host app aborts in a test session" (0 of 6
tests ran; now 6 of 6). `--variant noshare` turns it off; `--variant services` gives a hosted run the full services.

## Metal

App-hosted test runs take the same Metal rule as `frostline up --app`: the Indium Metal layer is on when the host app
embeds Flutter or calls `MTLCreateSystemDefaultDevice`; `--variant indiummetal` forces it and `noindiummetal` turns it
off. Logic bundles (the `xctest` agent) have no Metal device.

## Swift Testing

Swift Testing results are read from its console lines, including tests with a display name (`@Test("Title ...")`,
printed quoted; they were not counted before v58) and parameterized tests (one result per test, not per case).

## Not yet

- Swift Testing tests are not skipped individually on a relaunch (XCTest's skip list does not cover them); a hung Swift
  Testing test ends the run, and the tests after it are reported as not run.

## UI tests (XCUITest)

**Status (canon4.26 + lab 2 C101–C106): not passing yet.** A UI test target now finishes XCTest's initialization
(the runner is sent to the background by a Home press) and runs its test methods. A test fails at its first
`XCUIApplication().launch()`: the host runs one app per device, so the app under test is not started
(`Failed to launch <bundle id>: Timed out attempting to launch app`). `frostline test xctest` exits 1 with `"finished": true`
and each UI test method failed. Logic tests and app-hosted unit tests are unaffected.

### How to run one

Build the test products on any machine (Xcode, or the build stream's `flb build-for-testing`), then point `frostline test xctest`
at the products directory and its `.xctestrun`:

```
frostline test xctest path/to/Products --xctestrun path/to/Products/MyApp_UITests.xctestrun --json
```

No extra flag is needed. A target is a UI test target when its `.xctestrun` entry has `IsUITestBundle` and
`UITargetAppPath` (Xcode writes both). Frostline then:

- copies the app under test (`UITargetAppPath`) next to the runner (`MyAppUITests-Runner.app`) in the test input;
- writes the runner's XCTest configuration with `initializeForUITesting`, `targetApplicationPath` and
  `targetApplicationBundleID`, as Xcode does;
- hosts the simulator runtime's own test daemons in the device, each started on its first use, as `launchd_sim` would:
  `testmanagerd` (`/Developer/Library/LaunchDaemons`), the automation-mode writer
  (`com.apple.dt.automationmode-writer`) and `notifyd`;
- answers `testmanagerd`'s launchd socket activation (its plist's `Sockets`, `TESTMANAGERD_SIM_SOCK`);
- serves the system-wide accessibility server (`com.apple.iphone.axserver-systemwide`, which backboardd serves on a
  device) from a small demand job built on AXRuntime's own server code, and keeps each app's own accessibility server
  (`com.apple.iphone.axserver`, registered per process) so `testmanagerd` finds an app's server by its pid;
- starts the run with application accessibility and automation switched on (the state `testmanagerd` sets at its
  session start), so UIKit loads its accessibility and registers the app's server.

- gives `testmanagerd` the HID event system's event-injector role: its Home presses, touches and keys arrive in the
  host as decoded events (a virtual service it creates and dispatches through, as on a device);
- turns a Home press into the host's Home action: the app scene's settings go to the background and RunningBoard reports
  the app as no longer visible, so the runner backgrounds as on a device.

Variant tokens: `notestmanagerd` leaves the daemons out; `noaxserver` leaves the accessibility servers out. `logs.testmanagerd` mirrors the daemon's own log to
`frames/testmanagerd.stderr` (diagnostic); `logs.axsystemwide` does the same for the system-wide server.

### What works and what does not (lab 2 turn 48, measured)

| Step | State |
|---|---|
| Runner launches, reads its UI configuration | works |
| `XCUIInitializeForUITesting` connects to `testmanagerd` (daemon session) | works |
| `testmanagerd` socket activation | works |
| Automation Mode enabled | works |
| Accessibility "loaded" notification | works (Frostline posts it from the app) |
| System-wide accessibility server | works: `AXDisableAccessibilityOnTermination() returned kAXErrorSuccess`, "Finished loading AX" |
| The app's own accessibility server, found by pid | works: the app checks it in, another process reads the app's elements through it |
| Home press and backgrounding the runner | works: `testmanagerd`'s Home press (consumer page 0x0C, usage 0x40) reaches the host, the runner's scene goes to the background and its RunningBoard state follows; about 10 s per press (the press waits on a part of the HID protocol not served yet) |
| `XCUIApplication().launch()` of the app under test | **missing**: the host runs one app per device; the app under test needs its own process, scene, display and touch routing in the same device |
| Element queries (`debugDescription`, `buttons["…"]`) | not reached (they come after the launch) |
| Taps, typing, swipes | arrive in the host as decoded events (same path as the Home press); not yet delivered to an app |

Environment switches (runner environment): `FROSTLINE_IOHID_INJECTOR=0` keeps `testmanagerd` off the HID event system;
`FROSTLINE_HOST_HOME=0` keeps the scene in the foreground on a Home press.

Until the rest lands, keep UI targets out of CI gates that need a pass. Run unit and app-hosted tests as before.
