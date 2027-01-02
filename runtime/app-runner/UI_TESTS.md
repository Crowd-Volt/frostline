# Hosted UI tests: how they work

How to run UI tests is in [canon/docs/TESTING.md](../../canon/docs/TESTING.md). This page has what was measured while the route was built.

MEASURED: the target application can run as a separate, audited UIKitApplication job beside the test runner. AX registration/status, a separate FrontBoard scene, genuine element queries and synthesized single-contact touches reach the fixture test. A UI test turns this on by itself: `canon/stack/runner/launch.py` sets `FROSTLINE_UITEST_TARGET_JOB`, `FROSTLINE_UITEST_APP_SCENE` and the hosted tree for a product with an app under test. A value of the caller's own wins.

MEASURED: this requires a configured Frostline kit containing these changes, an admitted XCTest platform, and built simulator test/target products. Frostline can assemble the runner locally as described below. Keep Apple platform files and built products outside the repository.

```bash
frostline test xctest "$PRODUCTS" --xctestrun "$XCTESTRUN" \
  --name tiny-ui-1 --max-iterations 1 --test-hang 420 --stall 480 --json < /dev/null
```

MEASURED: run each repetition with a fresh name and wait for it to exit before starting the next. `FROSTLINE_UITEST_APP_SCENE=1` implies application UIS/HID admission and synthesized-event delivery. It retains separate full audit tokens and scene leases; only the foreground scene holds the display grant. `FROSTLINE_UITEST_SYNTH_EVENTS=0` disables synthesized-event delivery. `FROSTLINE_UITEST_APP_SCENE=0` keeps the ordinary host path.

MEASURED: the optional description observer (`FROSTLINE_CHILD_ENV_FROSTLINE_XCT_DUMP_ACCESSIBILITY=1`) asks `XCUIApplication` for `debugDescription` after the first completed test and caps output at 8192 bytes. It does not change the test or target binary. The hosted-tree module uses a per-pid channel and does not compete with the runner's channel.

MEASURED: the injector decodes IOKit's current event-system wire format with `IOHIDEventCreateWithDataInternal`, matching the client's `IOHIDEventCreateDataInternal`. The public legacy decoder loses child events and interprets current double coordinates as fixed-point values. Decoded contacts are rebuilt through Frostline's existing genuine touch/BKS attributes and audited queue transport. Multi-contact synthesis returns `ENOTSUP`.

MEASURED: visible counter tests pass 3/3; GRDB typeText passes 3/3, a second UIKit typeText fixture passes 1/1, and typeText plus typeKey passes 1/1.

MEASURED: for a separate smoke probe after the test body, also set `FROSTLINE_CHILD_ENV_FROSTLINE_XCT_PROBE_BUTTON=Add` (replace `Add` with the desired button identifier/label). The observer uses genuine XCTest query and tap APIs, then prints the resulting description. This changes target UI independently of the test verdict; it must never be counted as an application-owned UI-test pass.

## Source-only UI-test products

MEASURED: a UI target can omit its Apple runner from the products. Set
`IsAppHostedTestBundle` and `IsUITestBundle` to true, use an absent
`TestHostPath=__TESTROOT__/Suite-Runner.app`, and stage the built
`TestBundlePath=__TESTROOT__/Suite.xctest` and
`UITargetAppPath=__TESTROOT__/Target.app` beside the xctestrun.
The runner is assembled under writable device state from derived
`Developer/Library/Xcode/Agents/XCTRunner.app`; its template executable/name/id
metadata is instantiated there. Optional `TestHostBundleIdentifier` sets the id.
The platform and input products remain unchanged. Flattened bundles referenced
as `__TESTHOST__/PlugIns/Suite.xctest` also work. Root-level `Frameworks` and
`PackageFrameworks` may contain app-built dependencies.

MEASURED: re-run `setup --derive --xctest-platform DIR` with the complete simulator
platform. A platform with the runner uses a locally receipted derived layout even
when its XCTest files match the kit pins. The XCTest additions use the same CoreUI
color repositories as ordinary app launches. The white-frame/blank-label
configurations lacked these resources; after derivation both render real UI. Apple runner/framework bytes stay in local derived state
and never belong in the product archive, repository or mirror.

MEASURED: `setup --status --json` now exposes `ui_tests.supported=true`,
`version=1` and `runner_assembly=true`.
`ready` additionally checks the locally derived runner/automation frameworks and
presence of AX helper compile/link entries in the native prebuilt index. It is a
prerequisite check, not certification of an arbitrary product's launch configuration.
Missing `ui_tests` means an older
implementation; the front end can refuse that route immediately.

MEASURED: XCTest `typeText` uses Unicode HID events (type 30) on this platform.
Frostline preserves their payload while applying the same audited foreground keyboard
route as page-7 keys. Neither character payloads nor key values are logged.

INFERRED kit recording (on canon's build machine): pass source-only
UI products to `stack/kit/build.sh --record-prebuilt APP --record-ui PRODUCTS:TARGET`,
alongside the existing `--record-xct` logic/hosted fixtures. UI records are labelled
`xct.ui`; the kit builder requires both AX helper steps as well as the ordinary
DisplayHost/observer links. A hosted-only XCTest record cannot satisfy that gate.

MEASURED: Frostline applies `OnlyTestIdentifiers` to the native configuration through
`testsToRun`. The selector file is local to the test run. Positive identifiers
retain the spelling supplied by the xctestrun; adding both qualified and short
positive aliases can duplicate invocations. Skip-list aliases are unchanged.
If native selection cannot be applied, the helper exits instead of running the
whole bundle. Rebuild `xctconfig2.m` and re-pin `helper.json` when integrating it.

## Listing a bundle's tests

MEASURED: `frostline test xctest` lists a bundle's test identifiers
without a device, a session or Apple files:

```bash
frostline test xctest "$PRODUCTS" --xctestrun "$XCTESTRUN" [--target BLUEPRINT] --list --json < /dev/null
```

The result has `tests` (every `Class/method` identifier, sorted), `count`,
`classes` (tests per class), `selected`/`selected_count` (what the
xctestrun's `OnlyTestIdentifiers`/`SkipTestIdentifiers` keep; an identifier
is `Class` or `Class/method`), `only_identifiers_unmatched` (Only entries that
name no test), `ui`, `bundle`, `configurations` and `swift_testing`.
Completeness check: `selected_count` must equal the number of results a run
reports. The listing is static: it reads the bundle's Objective-C metadata the
way XCTest discovers tests at run time (XCTestCase subclasses, including
inherited test methods; argument-free `test*` methods; Swift `throws` and
`async` tests, whose selectors end `AndReturnError:`/`WithCompletionHandler:`,
are reported under their Swift names). It reads chained-fixup and classic
binaries, fat or thin, and both runner layouts (flattened, or
`__TESTHOST__/PlugIns`). A target repeated by test-plan configurations with
the same bundle lists once.

MEASURED: Wikipedia's WikipediaUITests lists 84 tests in 6 classes, and
its source has 84 `func test` in the same six files. The Xcode-built
and Linux-built counter fixtures each list
`FixtureUITests/testTapIncrements`. Kickstarter's unit bundles list 2,030
(LibraryTests), 345 (KsApiTests) and 2 (KDSTests) tests. A listing takes
about 50 ms.

Not listed: Swift Testing `@Test` functions are not Objective-C metadata.
A bundle with a `__swift5_tests` section reports `swift_testing: true`, and
its tests appear only in a run's `swift_testing_runs`. `--only` takes their
names all the same ([TESTING.md](../../canon/docs/TESTING.md)). NetNewsWire-iOSTests
and Ice Cubes' ModelsTests are such bundles (`count` 0, `swift_testing`
true).

## Launch options, terminate and relaunch

MEASURED: testmanagerd's open request carries
`XCUIApplication.launchArguments` and `launchEnvironment` inside
`__DebugOptions` (`__Arguments`, `__Environment`). The top-level option keys
are `__ActivateSuspended`, `__DebugOptions`, `__LaunchIntent` and
`__UnlockDevice`. Frostline gives them to the target job's next spawn: the
arguments follow the program, and the environment is applied before the
runtime's own per-job settings. Keys starting with `DYLD_`, `LINUX_`,
`FROSTLINE_` or `__XPC_`, and `XPC_SERVICE_NAME`, are refused and counted. The
host log shows only counts and key names
(`frostline-open-application launch-options ... arguments=2
environment_keys=FL56_ENV`, `linux-display job-launch-options tag=uitarget
arguments=2 environment=1 refused=0`); values are never logged. A request
over the bounds (256 arguments, 128 variables, 64 KiB) is refused rather than
launched without its options.

MEASURED: Frostline answers RunningBoard's `executeTerminateRequest` for hosted
top-level application jobs. `XCUIApplication.terminate()` and the implicit
terminate before each `launch()` kill the target, the reaper treats that as
an orderly stop (no crash count, no automatic relaunch), observers receive
the not-running state, and the next open request starts a new process. The
open completion now waits for a live pid; before, it could return the reaped
pid, and XCTest reported "did launch, but has since exited or crashed". It
also waits until the system knows the new process: a pid is there before its
program has begun, and on a busy machine XCTest gave up an app that way while
it was starting. A
crashed application job now idles until its next open request instead of
being relaunched behind the test.

Kill switches: `FROSTLINE_UITEST_LAUNCH_OPTIONS=0` and
`FROSTLINE_UITEST_TERMINATE=0` restore the turn-55 behaviour.

## Product notes

MEASURED: `PkgInfo` is not needed in a UI-test product. No runtime, launcher
or CLI source reads it; `CFBundlePackageType` in Info.plist is what counts. The
Linux-built counter fixture (its app has no `PkgInfo`) passes 3/3. Lab
fixtures without `PkgInfo` also work: LaunchApp56 as a UI target, and
MapTiles56 through `frostline up` (LaunchServices registration). The assembled
runner keeps the derived XCTRunner's own `PkgInfo`. Products should not carry
it, and the runtime does not need to synthesize it.

MEASURED: build the app under test in the configuration the UI-test scheme
tests with. Wikipedia's `Wikipedia` scheme tests in `Test` (`-DTEST`), which
compiles `@main MockAppDelegate` with no UI. Its `WikipediaUITests` scheme
tests in `UITests` (`-DUITEST`, the real `AppDelegate`). A product built from
the wrong scheme launches, idles in its run loop and never draws, both under
XCUITest and with `frostline up`. Check the entry point with
`llvm-nm APP | grep 'C5\$mainyyFZ'`.

## Target registration, touch shape and the tab bar

MEASURED: the target app is registered with LaunchServices together
with the assembled runner, as `xcodebuild` installs both. Without it,
UserNotificationsServer's client check fails for the target, and
`registerForRemoteNotifications` ends in
`didFailToRegisterForRemoteNotificationsWithError:` with a **nil** error.
Swift delegates crash on that nil (Wikipedia, SIGSEGV in
`swift_getErrorValue`). `FROSTLINE_UITEST_REGISTER_TARGET=0` registers only
the runner.

MEASURED: decoded XCTest contacts keep the major radius testmanagerd
sent (Recap's default 0.027), and CLI touches use the same contact shape.
`FROSTLINE_TOUCH_FINGER=legacy` restores the old finger.

## Hittability, screenshots and coordinate conversions

MEASURED: XCTest attaches a diagnostic screenshot to every element
resolution, including each `hittable` check. testmanagerd takes it through
`+[UIScreen initialize]`, which asks `com.apple.frontboard.systemappservices`
for `com.apple.uis.applicationSupportService`. On the UI-test route that
service is served to testmanagerd with its own initialization context. Before
this change its connection was invalidated, UIKitServices retried without end, and
every screenshot waited out its timeout (about 14 s each). That spent the 15 s
of a typical `exists == true && hittable == true` wait, and the frame faults
after it failed at once, so XCTest reported "Activation point invalid and no
suggested hit points based on element frame". Wikipedia's Home and Saved
smoke tests now pass. `FROSTLINE_UITEST_DAEMON_UIS=0` restores the refusal.

MEASURED: the system-wide accessibility helper answers AXRuntime's
hosted-coordinate conversions (91503-91506) with the identity, as Frostline
composites app contexts at the display origin. XCTest's activation-point
transform needs an answer; AXRuntime's own callers already assumed the
identity. `FROSTLINE_AXSW_HOSTED_IDENTITY=0` answers nothing, as before.

Diagnostics (runner, opt-in, frames and ids only):
`FROSTLINE_CHILD_ENV_FROSTLINE_XCT_DUMP_ACCESSIBILITY=1` with
`FROSTLINE_CHILD_ENV_FROSTLINE_XCT_PROBE_HITPOINT=<identifier>` prints the
element's hit-point inputs after the first test. `=trace` instead prints them
whenever XCTest fails a hit point, plus every attribute fetch with its
duration and error.

## Gesture start and the animations-idle wait

MEASURED: testmanagerd plays each synthesized gesture through Recap,
which creates an IOHID virtual service per gesture and then waits for the
event system to open it. `-[RCPVirtualHIDService initWithIdentifier:properties:]`
`dispatch_group_wait`s up to 10 s, and only a `DeviceOpenedByEventSystem`
property set on the service (`-setProperty:forKey:forService:`) ends the
wait. The event system sets that property on every service it opens. For a
client's virtual service, it arrives on the client's callback port
(`iohideventsystem_client` request 75007). Frostline's event-injector role
never sent it, so every tap began 10.0 s after "Synthesize event" (create to
first digitizer event: 10.001 s on each tap). The injector now keeps each
client's callback port from its open request. After creating a virtual
service, it sets the property through IOKit's own sender stub, which the
client acknowledges in about 2.5 ms. The host log line is
`iohid-injector-virtual-service-opened` (ids and result only). Wikipedia's
onboarding test went from 52.5 s to 22.8 s. `FROSTLINE_UITEST_HID_OPENED=0`
restores the 10 s wait.

MEASURED, not a Frostline defect: "App animations complete notification not
received" (60 s per wait) on Wikipedia's Home comes from the app. XCTest's
in-app `XCTAnimationsIdleNotifier` counts every `-[UIViewAnimationState
animationDidStart:]`/`animationDidStop:finished:` with no filter. On a fresh
feed, `ExploreViewController.updateFeedSources` calls `beginRefreshing` and
then `scrollToTop()`. That scrolls to `y = 0 - contentInset.top` (0), not to
`-adjustedContentInset.top` (-132), so the refresh control ends up off-screen.
With `_visibleHeight` 0, `-[UIRefreshControl _endRefreshingAnimated:]` goes
straight from refreshing (3) to idle (0). `-[_UIRefreshControlModernContentView
didTransitionFromState:toState:]` resets the spinner only on a transition
from state 4, so the spinner's repeating `CAKeyframeAnimation` (a UIView
animation) never stops. XCTest's count stays at 1 until the Explore view
leaves the window. INFERRED: a Mac simulator behaves the same; every step is
app or UIKit code. In `testHomeBottomTabsCanBeTapped` the waits end once the
Places tab replaces Home (MEASURED: 4 waits before, none after). INFERRED:
a launch whose feed already has sections does not scroll, and does not
stall.

MEASURED: two per-launch bounds of 8 never freed a slot, so a run's
9th app launch failed. A UI-test run relaunches the app under test for every
test. First, the view-service UIS endpoint (listener.m) refused the 9th pid
without end (3,199 refusals), and XCTest failed with "Application ... has not
loaded accessibility". Second, after that fix, `scene_configure_secondary`
(display.c) gave the 9th launch no scene (ENOSPC), and XCTest reported "App
event loop idle notification not received" and found no elements. Both bounds
now count live jobs: the UIS endpoint drops targets whose pid is no longer a
running UI job (`frostline-viewsvc-uis pruned=N live=M`), and a replaced
foreground scene frees its slot. Wikipedia's HomeUITests (9 tests, 9 launches)
passes its 9th test in 16.7 s; SavedUITests runs 39 launches in one session.
`FROSTLINE_UIS_PRUNE=0` restores both fixed counts.

The `{-1,-1}` activation points were fixed below.

Diagnostics used (lab tools, not shipped): an inserted counter that mirrors
`XCTAnimationsIdleNotifier` and walks the layer tree for outstanding
animations, and a runner insert that prints XCTest's hit-point inputs
whenever `-[XCElementSnapshot hitPoint:]` is not hittable (the turn-58 trace
printed only nil results).

## Hit points, device orientation and a target insert

MEASURED (STOPGAP until Darling D175): XCTest's hit point for an
element is the app's answer to accessibility attribute 2062. The app answers
it in automation mode only when the request's client type deserves
automation (`AXDoesRequestingClientDeserveAutomation`: 1, 2 or 8). The
client side (testmanagerd) sends the type AXRuntime derives once from
`proc_name(getpid())`: `testmanagerd` is 2 (XCTest). Darling answers
`proc_name` from the Linux comm, which is `mldr` for every Darwin process,
so the requests arrived as client 0. The app then hit-tested in VoiceOver
mode, where a table section's `UIButton` is hidden behind a mock element and
a reading-list cell in edit mode or a SwiftUI button never hits itself. It
answered `{-1,-1}`: "Activation point invalid" / "not hittable".
`LinuxAXLookupCache` (already in every hosted job) now sets the type
AXRuntime would have derived (`AXOverrideRequestingClientType(2)`) when
`proc_name` disagrees with the program's name. Log line:
`frostline-ax-client program=testmanagerd proc_name=mldr type=2`.
`FROSTLINE_UITEST_AX_CLIENT=0` = off. The real fix is Darling D175
(`canon/darling/series/0170-D175-*`): `proc_name` from the executable path.
With it, the override logs `name ok` and does nothing.

canon4.35 ships Darling D175 and removes the override (its log lines and
`FROSTLINE_UITEST_AX_CLIENT`): AXRuntime derives the type itself.

MEASURED: `XCUIDevice.orientation = ...` reaches testmanagerd, which
calls `BKSHIDServicesSetDeviceOrientationForAutomation`. That is MIG 6000012
to backboardd's `com.apple.backboard.hid.services`. testmanagerd then waits
for BKSAccelerometer's `accelerometer:didChangeDeviceOrientation:`, which
follows the notify name `com.apple.backboardd.rawOrientation` and its state.
Nothing served that name, so every rotation failed with "Timed out waiting
for confirmation of orientation change". `FrostlineAXSystemWide` (the UI-test
route's backboardd stand-in) now checks in the name, serves that one request
by setting and posting the notify state, and answers other routines with
MIG_BAD_ID. `FROSTLINE_UITEST_ORIENTATION=0` = off.

The interface follows the device. The helper also writes the
orientation to `FRAMES/device-orientation` (DisplayHost is not in the app's
notifyd namespace: `notify_register_dispatch` answered 9 there), and
DisplayHost's FrontBoard host, which stats that file every 100 ms, sends each
scene `UIApplicationSceneSettings.deviceOrientation` (UIKit's
`UIDevice.orientation` and `UIDeviceOrientationDidChangeNotification` follow
it) and, for a foreground scene whose app supports it, the matching interface
orientation through C98's rotation path (device LandscapeLeft 3 = interface
LandscapeRight 4; PortraitUpsideDown only for an app that launched so;
FaceUp/FaceDown keep the interface). The UI-test target is a secondary scene,
so every scene follows; a background one (the runner) learns the device
orientation only. `frostline device rotate ORIENTATION` publishes the same file
through the touch injector (plan step 9). `FROSTLINE_RUNTIME_ROTATION=0` turns
every rotation of a running app off, this one too. MEASURED: Table60 `test11AppSeesDeviceOrientation` passes (was the
by-design failure), Glide (LandscapeRight only) stays put, the Table60 app
turns in all four steps of `frostline device rotate`.

The hinge of a phone with two screens: `XCUIDevice.shared.hinge?.angle = radians`
(XCUIAutomation of Xcode 27.3) asks testmanagerd too, but the one of iOS 27.2
for the iPhone Duo has no such request (READ). `uitest_hinge.h`, in
`LinuxAXLookupCache`, answers it in the test's own process: it writes the line
that `frostline device posture` writes and waits for the display host's answer,
so the word returns when the app stands on the other screen. Up to 18 degrees
the phone is closed, from 175 on open flat, between them half open, each with
that angle (MEASURED: where Apple's changes). The runner turns it on in a UI
test on such a phone only (`FROSTLINE_POSTURES`). Log line:
`frostline-uitest-hinge angle=... seq=...`.

Light and dark: `XCUIDevice.shared.appearance = .dark`. testmanagerd writes
UIKitServices' preference and waits 2 s for SpringBoard's notification (READ);
here nobody reads the one or posts the other. `uitest_appearance.h`, in
`LinuxAXLookupCache` too, answers in the test's own process with the line that
`frostline device appearance` writes, so the word returns when the scenes that
are up have the new look, and reading it says what the phone has. The runner
turns it on in every UI test (`FROSTLINE_UITEST_APPEARANCE`, the look the phone
starts with). Log line: `frostline-uitest-appearance style=...`.

Diagnostic (lab only, off by default): `FROSTLINE_UITEST_TARGET_INSERT`
(or `FROSTLINE_CHILD_ENV_FROSTLINE_UITEST_TARGET_INSERT` on the installed
route) = `/Volumes/SystemRoot/<host path>.dylib` loads that library into the
app under test, after the runtime's own inserts. The app child's
`FROSTLINE_CHILD_ENV_DYLD_INSERT_LIBRARIES` reaches the XCTest runner only.
`result.json` records it as `uitest_target_job.diagnostic_insert`. The probe
used then was an early `axprobe.m`, since removed.
