# Appium (`frostline appium`)

Appium's iOS driver (XCUITest) drives a device through WebDriverAgent, an XCUITest runner that serves HTTP. `frostline
appium` runs WebDriverAgent on a device as a UI test that never ends, bound to 127.0.0.1, and prints the capabilities an
Appium server needs to use it. No Mac is needed: Appium's own simulator build of WebDriverAgent runs as it is.

## 1. Get WebDriverAgent

WebDriverAgent is not part of Frostline (it embeds Apple's XCTest frameworks). Download Appium's simulator build from the
[WebDriverAgent releases](https://github.com/appium/WebDriverAgent/releases): `WebDriverAgentRunner-Build-Sim-arm64.zip`.
MEASURED 12-14 with v16.15.3 (sha256 `02f22b68338bd9c63b30626bb0c639f9e7d6fb260d3b9e30e72c3eb2dd710e1e`).

Your own build works too: on a Mac, from a WebDriverAgent checkout,

```sh
xcodebuild build-for-testing -project WebDriverAgent.xcodeproj -scheme WebDriverAgentRunner \
  -destination 'generic/platform=iOS Simulator' -derivedDataPath dd ARCHS=arm64 ONLY_ACTIVE_ARCH=NO \
  CODE_SIGNING_ALLOWED=NO CODE_SIGN_IDENTITY=-
```

and pass `dd/Build/Products` (or the folder holding `WebDriverAgentRunner-Runner.app`) as `--wda`.

## 2. Run it

The box needs Xcode's XCTest files once, as for any XCUITest run ([TESTING.md](TESTING.md)). Then:

```sh
frostline appium --wda WebDriverAgentRunner-Build-Sim-arm64.zip --app MyApp.app
```

`--app` is the app under test: WebDriverAgent can launch only that app in this run. The command stages both bundles, runs
them with `frostline test xctest` on the device `appium` (`--device NAME` picks another), waits for WebDriverAgent's
`/status`, and prints the URL (default `http://127.0.0.1:8100`, `--port N`), its MJPEG stream (port + 1000) and the
capabilities. It holds the device until Ctrl-C or `--minutes` (default 60). The first run on a box builds the device's
caches and can take a few minutes; `--json` prints the ready line as JSON. As with `frostline test xctest`, the run's log and
evidence stay in a `frostline-test-*` folder in the current folder.

## 3. Point Appium at it

Appium 2 or later with the XCUITest driver (`appium driver install xcuitest`), on the same machine:

```json
{
  "platformName": "iOS",
  "appium:automationName": "XCUITest",
  "appium:udid": "frostline",
  "appium:platformVersion": "26.5",
  "appium:webDriverAgentUrl": "http://127.0.0.1:8100",
  "appium:skipLogCapture": true,
  "appium:noReset": true
}
```

Use the `platformVersion` the command prints. Give no `app`, `bundleId`, `otherApps`, `fullReset`, `customSSLCert` or
`browserName`: the driver would install or reach the device through a Mac's tools, and fails. Start the app in the session:

```python
driver.execute_script("mobile: launchApp", {"bundleId": "org.example.MyApp"})
```

Appium Inspector: `appium --use-plugins=inspector --allow-insecure='*:cors'` (install it with `appium plugin install
inspector`), open `http://localhost:4723/inspector`, set Remote Host to `localhost`, and paste the capabilities.

From a laptop, forward the box's port to the laptop's own loopback: `ssh -L 127.0.0.1:8100:127.0.0.1:8100 BOX`, and run
Appium on the laptop. (A bare `-L 8100:...` listens on every interface of the laptop when its ssh config sets
`GatewayPorts yes`.)

## What works

MEASURED 12-14 (Appium 4.1, XCUITest driver 13.10, iOS 26.5 device, an open-source news reader as the app under test;
36 of 36 calls passed): find element (accessibility id, predicate, class chain, XPath), tap, type and read back a text field, swipe and
scroll, screenshot, page source, window size, alert text and accept, launch, terminate, activate and app state of the app
under test, lock, orientation, deep links, clipboard, hardware buttons, and Appium Inspector (screenshot, element tree,
selectors).

## What does not

- **One app per run.** Launching another app fails with "no such application in this launch". Run `frostline appium`
  again with that app as `--app`.
- Installing, removing or listing apps (`installApp`, `removeApp`, `isAppInstalled`, `mobile: listApps`), the device
  clock, `mobile: shake`, and permissions (`mobile: setPermission`, `getPermission`) use a Mac's simulator tools and fail.
- System alerts report 0 by 0 frames; their text and accept/dismiss work.
- `hideKeyboard` fails where the keyboard has no dismiss key (as on a simulator): tap the app's own button instead.
- WebDriverAgent has no authentication: any process on this machine (devices included) and anyone at the far end of an
  `ssh -L` can drive the device while it runs, as with WebDriverAgent on a Mac. `frostline appium` is refused on a team
  box (another member could reach the port), through `--context`, and under sudo. A web page open in a browser on the
  same machine can reach it too (WebDriverAgent checks no Host or Origin, so DNS rebinding works): close untrusted pages
  while it runs. On a Linux machine with other accounts that is not a Frostline team box, another account could bind the
  port first: once WebDriverAgent answers, `frostline appium` checks that every listener on its two ports is your
  account's (`/proc/net/tcp`) and stops without printing the capabilities if not. Run it on a box of your own.
- It runs on a device of its own (`appium`, or `--device NAME`) and is refused when a device of that name is already up,
  since it takes its device down when it ends.
- If the `frostline appium` process is killed outright (SIGKILL, a crash), WebDriverAgent and the device stay up until
  `--minutes` runs out: stop them with `frostline --device appium down`.
