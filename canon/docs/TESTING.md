# Testing apps with `frostline test`

> Lab 3 owns this file (the `frostline test` runner, v58). Lab 2 turn 46 adds only the **UI tests (XCUITest)** section
> below; merge it into lab 3's version of the file and keep lab 3's text where the two overlap.

## UI tests (XCUITest)

**Status (canon4.26 + lab 2 C101–C104): not passing yet.** A UI test target runs up to XCTest's accessibility load and
then stops; `frostline test` exits 1 with `"ok": false, "finished": false` and 0 tests run. Logic tests and
app-hosted unit tests are unaffected.

### How to run one

Build the test products on any machine (Xcode, or the build stream's `flb build-for-testing`), then point `frostline test`
at the products directory and its `.xctestrun`:

```
frostline test path/to/Products --xctestrun path/to/Products/MyApp_UITests.xctestrun --json
```

No extra flag is needed. A target is a UI test target when its `.xctestrun` entry has `IsUITestBundle` and
`UITargetAppPath` (Xcode writes both). Frostline then:

- copies the app under test (`UITargetAppPath`) next to the runner (`MyAppUITests-Runner.app`) in the test input;
- writes the runner's XCTest configuration with `initializeForUITesting`, `targetApplicationPath` and
  `targetApplicationBundleID`, as Xcode does;
- hosts the simulator runtime's own test daemons in the device, each started on its first use, as `launchd_sim` would:
  `testmanagerd` (`/Developer/Library/LaunchDaemons`), the automation-mode writer
  (`com.apple.dt.automationmode-writer`) and `notifyd`;
- answers `testmanagerd`'s launchd socket activation (its plist's `Sockets`, `TESTMANAGERD_SIM_SOCK`).

Variant tokens: `notestmanagerd` leaves the daemons out. `logs.testmanagerd` mirrors the daemon's own log to
`frames/testmanagerd.stderr` (diagnostic).

### What works and what does not (lab 2 turn 46, measured)

| Step | State |
|---|---|
| Runner launches, reads its UI configuration | works |
| `XCUIInitializeForUITesting` connects to `testmanagerd` (daemon session) | works |
| `testmanagerd` socket activation | works |
| Automation Mode enabled | works |
| Accessibility "loaded" notification | works (Frostline posts it from the app) |
| System-wide accessibility server (`com.apple.iphone.axserver-systemwide`) | **missing**: XCTest stops with `Failed call to AXDisableAccessibilityOnTermination: kAXErrorServerNotFound` |
| `XCUIApplication().launch()` of the app under test | not reached (the host launches only the session's own app today) |
| Element queries (`debugDescription`, `buttons["…"]`) | not reached (needs the accessibility servers) |
| Taps, typing, swipes | not reached |

Until the rest lands, keep UI targets out of CI gates that need a pass. Run unit and app-hosted tests as before.
