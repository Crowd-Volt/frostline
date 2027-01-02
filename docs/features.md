# What you can do with Frostline

What Frostline does, grouped by what you want to get done, with one example each. Commands run on the box, the arm64 Linux
machine that Frostline is installed on. The [command reference](reference/cli.md) has every command with all its options, and
the [agent API reference](reference/agent-api.md) every call a script can make.

Features marked **(preview)** work, but their options may change.

| I want to | |
|---|---|
| [Run an app](#run-an-app) | start, stop, choose a device and its language |
| [Drive it](#drive-it) | tap, type, swipe, from a shell or a script |
| [Check it](#check-it) | read the screen, wait, expect, compare pictures |
| [Look at animations](#look-at-animations) | freeze, step, record, measure |
| [Change device conditions](#change-device-conditions) | appearance, location, permissions, push, media |
| [Save and fork app data](#save-and-fork-app-data) | snapshots, and a second device from the first |
| [Test](#test) | Maestro flows, XCTest and XCUITest, a screen matrix |
| [Review a change](#review-a-change) | compare two builds, keep a run as named states |
| [Work on a React Native app](#work-on-a-react-native-app) | Metro, reload, your own backends; release builds with no Mac |
| [Let an agent do it](#let-an-agent-do-it) | MCP, typed scripts, the agent skill |
| [Work from a laptop, or share a box](#work-from-a-laptop-or-share-a-box) | over `ssh`, with the laptop client, as a team |
| [Run in CI](#run-in-ci) | the GitHub Action |
| [Find out why something failed](#find-out-why-something-failed) | logs, autopsy, doctor, report |
| [Run many devices](#run-many-devices) | named devices, one script on all of them |

## Run an app

**Start an app.** One command starts a device and opens the app. The built-in Settings app needs no build.

```sh
frostline up settings
frostline up ./MyApp.app          # your own arm64 simulator build
frostline app add MyApp.app       # or add it once, then use its name
frostline up MyApp
```

A device stops by itself after 23 minutes. `--minutes N` changes that, up to 1440.

**Restart or stop it.**

```sh
frostline relaunch
frostline down
```

**Swap in a new build without a new device.** Start with `--dev`, then relaunch with the build you just made.

```sh
frostline up MyApp --dev
frostline relaunch --app ./MyApp.app
```

`up` never swaps the app on a device that is up. When that device runs an older build than the one you just made, the answer says so and
names the command that starts the new one.

**Choose the device.** iPhone 17 is the default. `ipad-a16` is an iPad: [what it does and does not do](compatibility.md#ipad).
The iPhone Duo folds, and runs on an iOS 27.2 of its own: [how to set it up](compatibility.md#iphone-duo).

```sh
frostline device types
frostline up MyApp --device-type iphone-17-pro-max
frostline up MyApp --device-type ipad-a16
```

**Set the language, time zone and status bar at launch.** Useful for screenshots that must look the same every time.

```sh
frostline up MyApp --appearance dark --language ja --locale ja_JP --timezone Asia/Tokyo --status-bar-941
```

**Start on another date.** A trial that ends, the last evening of the year, a card that has expired. The clock runs on from
there, and animations keep their speed. Files keep the real time, and an https call fails on a date when the server's certificate
is not valid.

```sh
frostline up MyApp --date "2027-12-31 23:58"
frostline up MyApp --date +30d
```

**Pass launch arguments and secrets to the app.** Secrets come from a file that only you can read (mode 600). The app gets
them in its environment. They are not on any command line, and not in the logs, the run record or a `report` bundle.

```sh
frostline up MyApp --app-arg=-useStaging
echo '{"LOGIN.TOKEN": "abc123"}' > secrets.json && chmod 600 secrets.json
frostline up MyApp --secrets secrets.json --secret-env API_TOKEN=LOGIN.TOKEN
```

**Keep a phone you are signed in on to yourself.** A private phone answers only commands that have its key. Every other command,
script, page or agent of your account is refused, and sees only that there is one private phone, never its name or its app.

```sh
(umask 077; head -c 32 /dev/urandom | base64 > ~/phone.key)     # the key: a file that only you can read
frostline --device mine up MyApp --private ~/phone.key
export FROSTLINE_DEVICE_KEY=~/phone.key                         # from here on this shell has the key
frostline --device mine look
```

It stays private after `down`, because what the app saved, its logins too, is still there. `frostline --device mine state clear --all
--private` ends that and erases what it saved; it works without the key as well, so a lost key costs you the data and nothing else.
Its runs, their logs and test results stay shut after that, to everybody. A `fork` of it is private too. `frostline down` needs no key. A private phone keeps out your own other pages, scripts and mistakes, not a program that runs as your
account: such a program can read the key's file.

Limits: Frostline runs arm64 simulator builds, and App Store downloads do not run. `frostline` builds no apps: on Linux our
[build tools](../buildkit/README.md) (alpha) do.
[What works](compatibility.md) · [App bundles](../canon/docs/INSTALL-CONTRACT.md)

## Drive it

**Tap, type, swipe and press keys.** Use the text you see on the screen, or a point.

```sh
frostline tap "General"
frostline tap 200 400
frostline type "hello"                   # letter for letter: iOS corrects none of it
frostline swipe 200 700 200 200 300      # from, to, and how many ms
frostline key return
frostline key back                       # the back button, or the edge swipe
```

**Set a slider, a switch, a stepper or a picker to a value.** Name the control and say what it shall show. A finger does it on the
screen, as a person would, and the answer has the value that the app shows afterwards, or says why it did not get there.

```sh
frostline tap "Volume" --set 80%
frostline tap "Wi-Fi" --set off
frostline tap "8 o’clock" --set - --set 9 --set 47 --set PM   # a date picker: one value for each wheel, - leaves one
```

A picker is named by what it shows now. A date picker that is only a button opens a calendar: tap the day there.

**Act and check in one call.** The command fails if the result does not show up.

```sh
frostline tap "General" --expect-visible "About"
```

A second tap on the same button does not wait for what the first one started. If you know that a page comes, name something on it, as
above. When the app still has something on its way, the second tap's answer says so in `last_tap_pending`: `page`, `request`, `timer` or
`work`. When something has come over the button in the meantime, nothing is tapped, and the answer (`occluded`) says what it was.

**Pinch, rotate and drag.**

```sh
frostline gesture pinch 201 437 1.5      # zoom in at a point
frostline gesture rotate 201 437 90      # two fingers, a quarter turn
```

**Answer alerts as they appear,** from a script. The handler runs whenever an alert comes up.

```ts
d.when("alert", (e) => e.tap("Allow"));
d.tap("Take a photo");
```

To allow every permission alert in CI, start the app with `frostline up MyApp --auto-allow-alerts`.

**Skip the slides** when a run only wants the result: `frostline up MyApp --instant-navigation` lands pushes, pops and zooms at
once. Sheets and the keyboard still move. It holds for that launch, `frostline status` names it, and so does every recording made
on it.

**Use an agent-device client (preview).** `frostline agent-device` lets an unmodified agent-device tool drive a Frostline
device.

```sh
frostline agent-device --device d1 -- agent-device snapshot -i
```

It finds elements by what they show (`press 'role=button label="Log in"'`), waits for them (`wait id=cart`), checks them
(`is visible id=cart`) and answers alerts (`alert accept`). It also swipes, opens links, turns the phone, uses the clipboard and
changes settings (`settings appearance dark`).

## Check it

**Read the screen.** `look` lists what a person sees, with a point for each item. `--out` saves the picture.

```console
$ frostline look
Screen: 18 labels
  82.5,140     text    "Settings"
  201,319.3    button  "General"
  201,371.3    button  "Accessibility"
  ...
$ frostline look --out home.png
```

When a part of the app answers too slowly to be read, or a busy machine leaves no time for all of the screen in one look, `look` says
that a part is missing and what to do; `wait`, `expect` and `tap` then say so too, instead of only "not found". Each `look` starts at
the top of the screen; `wait LABEL`, `tap LABEL` and `expect --visible LABEL` with no other condition read on where one look had no more
time, so they find a label that `look` could not list. A label counts as gone only when the whole screen was read without it: until then
`expect --gone` fails and `wait --gone` waits on. In the same way `expect --navigated` takes only what the unread part cannot explain
for another screen: a new title or back control; so do `key back`, which else says that it cannot tell, and the `navigated` of a tap,
which is then `null`. `wait --new` needs all of the screen from before the last action, and `tap LABEL --index -1` all of the screen now.
`--allow-unread` accepts the part that was not read, for an app that is always slow (`allowUnread: true` in a script, and in a flow's
`assertNotVisible`, `extendedWaitUntil` and `when`).

**Wait for something, or require it.**

```sh
frostline wait "Home"
frostline wait --still                          # until the screen stops moving
frostline expect --visible "About" --gone "Loading"
```

**Compare with a saved picture.** Hide the parts that always change with `--mask`.

```console
$ frostline look --out base.png
$ frostline look --compare base.png --mask 0,0,402,50
✓ matches base.png (0.00% of 351,348 pixels differ)
```

Limit: screens are close to Apple's Simulator, not always identical. Compare Frostline pictures with Frostline pictures.
[How close](compatibility.md)

**Check accessibility.** `--audit` looks for buttons with no label, labels that are no words (`ic_star_fill`), touch targets under
44 x 44 points, weak contrast, and controls hidden from VoiceOver. It exits with 1 when it finds an error, or when it could not read
all of the screen, so a script can stop on it. After the findings it says how to fix each kind; `--json` gives the same with frames.
It also names what it could not measure, which is not a failure: text over a photo or a gradient, and what moves while it looks.

```console
$ frostline look --audit
✗ 4 errors, 8 warnings, 2 notes (13 controls checked for labels, touch targets and contrast)
  error    contrast           text "Pale text on white" at 16,125.7: the contrast is 1.82:1 (#BFBFBF on #FEFEFE), under 4.5:1
  error    missing-label      button at 16,194.3: the button has no label: VoiceOver says only "button"
  warning  label-not-readable button "ic_star_fill" at 196,194.3: the label "ic_star_fill" is an identifier, not words for a person
  warning  touch-target       button "Close" at 144,332.7: the touch target is 17.3 x 15.3 points, under 44 x 44
  ...
```

Limit: it reads one screen, as it is now, up to three times when it moves. It does not see cut-off text, text that ignores the text
size, a view that takes taps and does not say it is a button, or a SwiftUI button with `.accessibilityHidden(true)`. It does not
replace a try with VoiceOver.

## Look at animations

**Freeze the app and step it.** Each step shows one frame, and `--out` saves every frame as a PNG.

```sh
frostline frame freeze
frostline frame step 10 --out frames/
frostline frame resume
```

**Film every frame of a transition, sharp.** An input sent to a frozen app plays as you step. `--scale native` saves each frame
at the app's own resolution (1206x2622 on an iPhone 17) in place of 402x874. No frame can be missed, however busy the
machine is, because the app's clock waits for each one.

```sh
frostline frame freeze
frostline tap 200 400
frostline frame step 60 --scale native --out film/
frostline frame resume
ffmpeg -framerate 60 -pattern_type glob -i 'film/*.png' -pix_fmt yuv420p film.mp4
```

While the app is frozen, `frostline look --scale native` takes a sharp picture of the frame it is held at.

On 0.6.1 and older a sheet or another movement could stand half finished after `frostline frame resume`, mostly on a busy machine.
A touch on an empty place of the screen sets it going again.

**See what a tap sets off, in one picture.** `--frames` draws up to 24 frames on one sheet, in order, each with its time in
milliseconds. The app is stepped frame by frame until the screen stands still, so no frame is missed on a busy machine. It takes
5 to 20 seconds.

```sh
frostline tap "Open" --frames 8 --out open.png
```

In a script, `d.tap("Open", {frames: 8})` attaches the sheet to the answer.

**Record every frame.** The result has each frame, its time, and how many were missed. `--video` adds an MP4
with the app's sound in it (needs `ffmpeg`); `--native` takes the frames at the phone's own resolution,
and `--touches` draws a dot into the video wherever a finger was, so whoever watches it sees what was tapped.

```sh
frostline record take --seconds 5 --video
```

**Measure what moved.** With `layers`, a recording also keeps the position and opacity of every layer, and tells you what
moved, along which curve, and where frames were missed. From a shell: `frostline record DIR --layers`, then
`frostline record analyze DIR`.

```ts
const take = d.record({layers: true, during: () => { d.tap("Animate"); d.wait({still: true}); }});
console.log(take.presented, take.missed, take.moved);
```

**Measure smoothness, memory and CPU.**

```sh
frostline frame stats --seconds 5
```

Limits: a sharp step takes about 0.2 s per frame, a step at 1x about 0.06 s. One command steps at most 600 frames.
Everything is drawn on the CPU, so frame rates are not those of an iPhone. `frame stats` counts an app's frame rate only while it draws with Metal. `up --time-scale` is deprecated: [what replaces it](../canon/docs/TIME-SCALE.md).

**Find out why it is slow.** Start the profile, do what is slow, and stop it. The answer names your own functions, with what each
spent itself and with what it called, and says where the main thread stood whenever it answered nothing for 100 ms, and whether it
worked there or waited. It works on any build as it runs. Shares are what to go by: the milliseconds are this machine's, not an
iPhone's.

```sh
frostline device profile start
frostline tap "Feed" && frostline swipe up
frostline device profile stop --out feed.folded  # the file opens in speedscope.app
```

`frostline device profile 5` looks for five seconds. A build without its symbols shows `function at 0x...` in place of most names.

**Run its background task.** iOS gives an app a moment in the background when it likes, and a simulator never does.
`frostline device background-task` lists what the app registered, and with an identifier its own handler runs now:

```sh
frostline device background-task com.example.app.refresh                      # was done in 512 ms, with success
frostline device background-task com.example.app.sync --kind processing --expire-after 5   # does it stop when iOS says so?
```

An app that never says that it is done, or does not listen when its time is over, fails here; iOS would end it. A task that the app
itself calls failed is no error: the command exits with 0, and `success` in `--json` is false.

**Look into a web page in the app.** `frostline device web` lists the pages in the app's web views, runs a script in one, and tells what it
writes to its console. Any `WKWebView` will do, also in a release build: the app needs no change.

```sh
frostline device web                                             # 1  "Checkout"  https://example.com/cart
frostline device web "document.querySelectorAll('.item').length"  # 3
frostline device web --console                                   # ask once, do what is wrong, and ask again
```

The script runs with the page's own variables, and a promise is waited for. What stands in a password field is left out of the answer. The
page of a `SFSafariViewController` and a frame inside a page are not seen. To press or type as a person does, use `tap` and `type`.

**Know what a person would have felt.** No picture shows a haptic. `frostline device haptics` lists them, from the first time that you ask:

```sh
frostline device haptics                     # they are kept from now on
frostline tap "Pay" && frostline device haptics   # notification success, 212 ms ago
```

It hears UIKit's feedback generators, SwiftUI's `sensoryFeedback` and the vibration of AudioToolbox. Core Haptics has no engine here, as in
Apple's simulator, and what a switch or a wheel plays by itself is not seen.

**Find what it leaks, and why an object is still there.** One call lists the app's own objects that nothing leads to any more, with the
ring in which they hold each other. `--who` shows the way from the nearest holder up to the global, the timer or the thread that keeps
an object.

```sh
frostline device memory                          # LOST 1 × DetailPage: DetailPage.viewModel → DetailViewModel.onClose → …
frostline device memory --who DetailViewModel
```

A page that a timer or an observer still holds is no leak, but it piles up. Count rounds to find it: `frostline device memory start`,
then open the page, go back and run `frostline device memory`, three times or more, the last time with `stop`. The answer names what
grew from round to round and the function that made it. The app stands still for about a tenth of a second at each look. Pictures of
the drawing service and the memory of web views are not seen.

`frostline device memory warn` sends the app the warning that iOS sends when memory is short, and says how much the app gave back: does
your picture cache empty itself?

## Change device conditions

| You want to | Command |
|---|---|
| switch light and dark | `frostline device appearance dark` |
| set the text size, more contrast or less motion | `frostline device accessibility --text-size accessibility-extra-large` |
| rotate | `frostline device rotate landscape-left` (the app turns only if it supports it) |
| fold an [iPhone Duo](compatibility.md#iphone-duo) | `frostline device posture closed`, `half` or `open` |
| set a location | `frostline device location set 37.3346,-122.0090` |
| drive a route | `frostline device location route "37.3346,-122.0090 37.3317,-122.0302" --speed 15` |
| drive a recorded track | `frostline device location route trip.gpx` (at its own average speed; `--speed` for another) |
| grant or revoke a permission | `frostline device privacy grant com.example.myapp camera` (`location` and `location-always` too) |
| answer an app that asks for Face ID | `frostline device face-id enroll` once, then `frostline device face-id match` or `no-match` when iOS's sheet is up |
| deliver a push notification | `frostline device push com.example.myapp payload.json` |
| open a URL or a deep link | `frostline device open-url myapp://settings` |
| read or set the clipboard | `frostline device clipboard --set "hello"` |
| add photos, videos or contacts | `frostline device media add beach.jpg people.vcf` |
| put files into the app | `frostline state push` (`frostline help media` has examples) |
| go Home, and come back | `frostline device home`, `frostline device foreground` |
| lock and unlock | `frostline device lock`, `frostline device unlock` |
| shake | `frostline device shake` |
| tilt or move the device (motion sensors) | `frostline device motion set --attitude 0,90,0` |
| show the camera a QR code or a picture | `frostline device camera set --code https://example.com` |
| give apps Bluetooth LE peripherals to scan | `frostline device bluetooth set --peripherals '[{"name": "Heart"}]'` |
| pause the whole device | `frostline device pause`, `frostline device resume` |
| let it sleep while nobody calls it | `frostline up MyApp --sleep-idle 3` (see below) |
| use another app's keyboard | `frostline device keyboard add KEYBOARD-ID` |
| trust your own root certificate | `frostline device trust ca.pem` |

**Let a device sleep between calls.** An agent thinks for seconds between two calls, and an app that animates or shows a map takes
CPU all that time. `frostline up MyApp --sleep-idle 3` lets the device sleep once 3 seconds pass without a call; the next call wakes
it and is answered as ever. A sleeping device takes no CPU and keeps its memory. `FROSTLINE_SLEEP_IDLE=3` in the environment, for
example in the entry of your agent's MCP server, does it for each `up` that does not say. Nothing sleeps unless you ask for it.

- `frostline status` and `frostline device list` say `asleep` and do not wake it. Neither do `state list` and a plain `logs`.
- A running script or test, a recording, a page that shows the device (`frostline view`), a person who holds it, an open port forward,
  a held clock (`frame freeze`) and the Metro of `frostline rn up` keep it awake.
- A start or a relaunch keeps it awake for 45 seconds, whatever its idle time. What a start needed and the device then gives back, some
  memory above all, is given back by then; a device that fell asleep earlier would hold it for as long as it sleeps.
- Devices of one machine share the compiled shaders and the check of the runtime's files. A device that compiles a shader or makes that
  check, which can take some minutes, falls asleep when it is done.
- The app stands still in its sleep, and then the time has jumped for it, as when an iPhone was locked. A timer or a local notification
  that came due meanwhile comes with the next call, late by the sleep. A server may have closed a connection. A page that was still
  loading goes on loading with your next call. If the app has to go on by itself while nobody calls, leave the option out, or wait for
  the result in the same call (`--expect-visible`).
- `frostline down`, `down --all` and the end of `--minutes` wake it first, so what the app saved last is kept.
- If `status` says `sleep_idle_unread`, the core cannot read the device's record for this, and the device stays awake.
- More devices fit on a machine whose devices sleep. Each new start asks how much CPU the running devices take: one that sleeps between
  calls counts with what it used in its last measured minute and a part of what it waited for a CPU. That is nothing when nobody called
  it, and never more than one that stays awake. One that never got to sleep, because its calls come faster than its idle time, counts as
  one that stays awake. Memory counts in full, asleep or not. If many sleeping devices are called at the same moment, all are slower.
- `--minutes` runs on. `frostline up MyApp --sleep-idle 0` on a device that is up ends it.

**See the app's HTTP calls, and answer in its server's place.** The app needs no change, no proxy and no certificate. This shows
the screens that are hard to get: the server is broken, the list is empty, the answer is late, there is no internet.

```sh
frostline net fake /api/cart --status 500        # or --body '{"items": []}', --delay 10, --fail offline
frostline relaunch                               # the app asks again
frostline look --out broken.png
frostline net calls                              # address, status, time and size of each call; net calls 7: one in full
frostline net clear                              # the app asks its real server again
```

A script says `d.net.fake({url: "/api/cart", status: 500})`. Passwords, tokens and cookies are hidden in what `net calls` shows.
Until you ask, nothing is recorded; then the record stays in the app's memory, not in a file. Web sockets, the pages of a web view,
background sessions and sockets of the app's own (Dart's HTTP in a Flutter app, gRPC) are neither seen nor faked, and `net calls`
names those the app has.

**Record a server's answers, and play them back later.** A test that asks a live server sees other data each day. Record the
answers once and give the app those:

```sh
frostline net calls                              # from now on the app's calls are kept
frostline relaunch                               # so that the calls of its start are among them; then walk the screens you need
frostline net record cart.json                   # the answers so far, into a file; --url /api/ takes only those addresses
frostline net replay cart.json --strict          # the app gets them again, now and after each relaunch
frostline net clear                              # the app asks its real server again
```

- `net record` takes the calls that only read (`GET`, `HEAD`, `OPTIONS`) and that went well. `--include-mutations` and `--include-errors` add
  the others. Of several answers from one address it keeps the last.
- With `--strict` a call that is not in the file fails as if offline. Without it, that call goes to the real server.
- `--match path` leaves out what stands behind the `?` when the app's calls are compared with the file.

**Do not record while you are signed in with a real account.** Headers that hold a password, a token or a cookie are left out of the
file. Its addresses, with all that stands behind the `?`, and the answers themselves are in it as they came: names, orders, and a token
that a server sends in its answer. Use a test account, and read the file before you commit it.

**Check the network from inside the device.** It reaches public hosts that the app has already contacted.

```sh
frostline net probe https://api.example.com/health
```

**Check that a reminder is set, without waiting for it.** The device writes a line when the app sets a notification of its own,
with its id and the seconds until it comes, and one when it delivers it:

```sh
frostline logs --native --all --grep "notification-settings (schedule|deliver)" --tail 5
```

The line has no title and no text, and there is none for a notification that the app takes back.

Limits: a push is simulated on the device, and nothing comes from Apple's servers. As on an iPhone, an open app shows no banner
unless it asks for one. A camera permission can be granted, and the camera shows a still picture, a QR code or a test pattern.
Face ID is Apple's simulator's: nobody is enrolled at first, and a keychain item that asks for a face is given without one. Try that
part on an iPhone.

## Save and fork app data

**Save the app's data, and start from it later.** Sign in once, then skip the login. The device must be down.

```sh
frostline down
frostline state save signed-in --app MyApp
frostline --device two state restore signed-in
frostline --device two up MyApp
```

A snapshot does not go over data that is already there: run `frostline state clear MyApp` first.

**Fork a running device.** The new device starts with the app data of the first one, as it is now, and with the same build of the
app, whatever was added under its name since.

```sh
frostline fork two
```

It copies data, not memory: the app starts again, and opens where it was left if it restores its state. The new device has
the type of the first one, so the fork of an iPad is an iPad, and it runs the same iOS.

**Go back to a state of a flow run.** Each `takeScreenshot` step names a state. After a run, you can open the app at one of
them: Frostline replays the steps up to it. `test flow` prints the run's id.

```sh
frostline up --state RUN:Compose
```

If you built and added the app again since the run, the new build starts, and the answer says that it is not the build of the run.
If another app has the same folder name by now, the run's own app starts, and the answer says that too.
A phone started with `--dev` that still runs an older build gets the new one when the flow begins with `launchApp`. Any other phone stays as
it is, and the answer names the command that starts the new build.

Limits: a snapshot holds the app's data and keychain items, so treat it like a password. `state save` refuses a device that got
photos from `device media add`.

## Test

**Run Maestro flows.** One file runs on the app that is up. A folder runs as a suite on up to 8 devices and writes
`junit.xml`.

```sh
frostline test flow login.yaml
frostline test flow flows/ --app MyApp --devices 4 --output results
```

Frostline runs a subset of Maestro:

| | |
|---|---|
| **App** | `launchApp`, `stopApp`, `killApp`, `clearState`, `clearKeychain`, `openLink` |
| **Touch and type** | `tapOn`, `doubleTapOn`, `longPressOn`, `swipe`, `scroll`, `scrollUntilVisible`, `inputText`, `eraseText`, `pasteText`, `inputRandomText` and the like, `copyTextFrom`, `pressKey`, `back` |
| **Check** | `assertVisible`, `assertNotVisible`, `assertTrue`, `extendedWaitUntil`, `waitForAnimationToEnd` |
| **Fold an iPhone Duo** | `devicePosture`, a step of Frostline's own |
| **Flow control** | `runFlow`, `repeat`, `retry`, `env`, `${...}` values, `runScript`, `evalScript` (JavaScript with `output` and `json()`, in a closed worker: no network, no files) |
| **Evidence** | `takeScreenshot`, `startRecording`, `stopRecording` |
| **The phone** | `setOrientation`, `setLocation`, `travel`, `setDarkMode`, `toggleDarkMode`, `assertDarkMode`, `assertLightMode`, `setPermissions`, `hideKeyboard`, `setClipboard`, `addMedia` |
| **Not supported** | `http` and `faker` in a script, airplane mode, the AI commands |

A step finds an element by `text`, `id`, `index`, `point`, its state (`enabled`, `selected`, `checked`, `focused`), its size (`width`, `height`, `tolerance`), or by
what is near it (`below`, `above`, `leftOf`, `rightOf`, `childOf`, `containsChild`, `containsDescendants`). `css` and `traits` are not supported.

`--dry-run` checks a file without running it, and names anything that is not supported.

**Save what you just did as a flow.** Use the app once, by hand, with commands or through an agent, and then write it down. There
is nothing to start before.

```sh
frostline relaunch --clear-state
frostline tap "Log in" && frostline type "ada@example.test" --into Email --submit
frostline expect --visible "Welcome"
frostline test save login.yaml
frostline test flow login.yaml
```

Every call that worked since the app's last start is a step. A tap is written by the identifier of what it hit, else by its words,
and by its place only when it hit nothing that has a name. `wait` and `expect` become checks. A flow without a check only walks
through, and the answer says so. Text typed with `--secret` or into a password field is not in the file, and neither are links: the
flow asks for them as variables, for `--env-file`. What a flow has no step for, like a pinch, stands in it as a comment.

**Run your XCTest and XCUITest bundles.** Build them with Xcode or with our [build tools](../buildkit/docs/tests.md)
(`build-for-testing`), then run them on Linux.

```sh
frostline test xctest Products/ --junit results.xml
frostline test xctest Products/ --devices 4      # a long suite on four devices at once, one report
```

If the products have several test targets, run one at a time: add `--target MyAppTests`. `--retry-tests-on-failure` runs a failed
test again, and `--enable-code-coverage` writes which lines the tests reached.

Scripts written for a Mac can keep some of their `simctl` lines: `frostline simctl --help` names them.

This needs the XCTest files from your own Xcode, copied once. A suite can also be spread over the jobs of a CI matrix. [Testing](../canon/docs/TESTING.md)

**Capture one screen in many settings (preview).** `matrix` runs a flow in light and dark, with text sizes and languages, and
writes one page with all the pictures. It can compare each with an older build.

```sh
frostline matrix --app MyApp.app --flow home.yaml --appearances light,dark --locales en_US,ar_SA
```

## Review a change

**Ask what a change did.** `review` plays the same steps on the old and the new build and sorts what differs: what you asked for,
what is a surprise, what only moved, what got slower. Each difference comes with the pictures of both sides, and the answer names
both builds and keeps the recordings it was read from. It also sees a crash, an error, a tap that does nothing, a movement that
changed and a picture that flashes by.

```sh
frostline review MyAppOld MyApp --flow buy.yaml --meant "Pay"
```

An agent asks the same in a script: `review.flow("Buy", {before: "MyAppOld", after: "MyApp", meant: ["Pay"]}, (d) => { ... })`, or
`review.compare(a, b)` for two recordings it made itself.

Whoever gets the folder can see for themselves whether it is true: `--check` makes the answer again from its recordings, without a
phone, and compares the two builds' files with those the phones ran.

```sh
frostline review --check answer/ old/MyApp.app new/MyApp.app
```

Limit: it knows only the screens the steps come by.

**Compare two builds.** Frostline runs one flow on both and reports what changed, step by step. The old build runs twice, so
that its own noise is left out.

```sh
frostline compare --base-app old/MyApp.app --head-app new/MyApp.app --flow home.yaml
```

**Keep a run as named states.** In CI, `review: true` packs each state's picture, accessibility tree and clip as files.
[Review a run](review.md)

## Work on a React Native app

**Edit JavaScript and reload,** with no new native build. `frostline rn` carries Metro and your backends to the device.
[React Native and Expo](react-native.md)

```sh
frostline rn up MyApp --forward 3000 --wait-for "Home"
frostline rn reload --expect "Home"
frostline rn tree "Sign in"        # the component that draws it, its line, its props and state
frostline rn down
```

Limit: Frostline does not start Metro for you.

**Release builds with no Mac in the loop.** A Mac builds the release app once; `rn push` puts each JavaScript
change into it on Linux, and refuses a change to native code. [Release builds without a Mac](react-native.md#release-builds-without-a-mac)

```sh
frostline rn push MyRelease --shell MyApp.app
```

## Let an agent do it

**Connect Claude Code, Codex or Cursor.** [Agents](agents.md)

```sh
frostline mcp install
```

The agent gets a device of its own and two tools: `execute` runs a script, and `search` finds the calls and their types.
Through the [laptop client](laptop.md) it also gets `app`, `rn` and `net`.

**Run the same script yourself.** A script is JavaScript or TypeScript. Its types are checked before anything runs.

```ts
// check.ts
d.up({app: "settings"});
d.tap("General", {expect: {visible: "About"}});
console.log(d.look().labels?.map((l) => l.label));
```

```sh
frostline run check.ts
```

Almost every command on this page is also a script call: `frostline device appearance dark` is
`d.device.appearance("dark")`. [Every call, with its type](reference/agent-api.md)

Limits: a script runs for 300 seconds unless you pass `--timeout`, up to 600. There are no timers: wait with `d.wait`.

## Work from a laptop, or share a box

**Work on the box over `ssh`.** Nothing to install on the laptop. This is the simplest way.

```sh
ssh you@BOX
frostline up settings
```

**Keep the agent on your laptop.** Its tools run over `ssh`, which must work without a password prompt.

```sh
claude mcp add frostline -- ssh you@BOX frostline mcp
```

**Use the laptop client** when your code, Metro or a backend is on the laptop. It sends builds and carries ports to the device.
Today it works best with both machines on one tailnet. [Do you need it, and how to set it up](laptop.md)

**Share one box.** Each person has their own devices, apps and login. [One person or a team](team.md)

```sh
sudo frostline team add ana
sudo frostline team ls
```

**Make a token for one device or one job.** `frostline token revoke NAME` ends it.

```sh
frostline token create --name ci --scope drive --device ci --ttl 7d
```

Limit: Frostline is not a sandbox. Share a box only with people you trust. [Security](../SECURITY.md)

## Run in CI

**Test every pull request on GitHub's arm64 runners.** The action installs Frostline, runs your tests, records a flow and
comments on the pull request. [CI](ci.md)

```yaml
with:
  app: build/MyApp.app
  flows: flows/
```

[The smallest workflow](ci.md#the-smallest-workflow) shows the whole file.

## Find out why something failed

```sh
frostline autopsy              # what went wrong in the last run, and what to try next
frostline logs --tail 50       # the app's log
frostline doctor               # is this machine set up right?
frostline run show             # what the last run did, call by call
frostline report --out /tmp    # one file to attach to a bug report
```

`report` writes a file and sends nothing. Read it before you share it: it can hold pictures of your app.

When an app ends right at its start, the run also keeps the screen as the app left it, `last-picture.png`. `up` and `autopsy` name it.
It stays in the run's folder and goes when the run goes; `report` does not take it.

**See what the variables hold at a line.** `device at` is a breakpoint without a debugger. The app waits at the line for the few milliseconds
that reading takes, and runs on. You get the variables there and who called:

```sh
frostline device at Cart.swift:42 --tap "Add"      # taps as soon as the app looks there, and prints what the line saw
frostline device at Cart.swift:42 --times 5        # five passes, for instance of a loop
```

```text
Cart.swift:42 in Shop.Cart.add(_: Shop.Item, times: Swift.Int) -> Swift.Double
  item = Shop.Item
    name: "milk"
    price: 1.25
  n = 0
  sum = 0
  called from ShopView.swift:17 in closure #1 () -> () in Shop.ShopView.body.getter
```

It works for Swift, also in closures, generic and async functions, and needs a Debug build on the machine that built it: the line is found in the
build's own debug information, which your command reads and the service never sees. What the compiler does not keep at that line is not listed,
nor is a variable that gets its first value there or later. Values are read field by field, and nothing of your app runs for it: a `description` of
your own is not asked. When the app that runs is another build than the one on the disk, the command says so.

**When iOS itself lacks something.** Most of iOS's own services start when your app asks for them, a few seconds of work the first time, and
end by themselves when nobody asks any more. Some never start here: what reports to Apple, what needs a radio, a car, a watch or an Apple
Account, and what belongs to a home screen. Then `frostline logs --native` says so once, and so does `frostline look`:

```text
Frostline: the app asked iOS for com.apple.metrickit.xpc (MetricKit), which does not run on this phone: a simulator has no reports
of its use, on a Mac neither. What needs it ends with the framework's own error.
```

`frostline logs --native` also says so, once, when a service that your app's question started ends again and again or cannot be started.
An app that asks for some fifty services in half a minute gets an error for each further one, so that the phone keeps threads for the app itself.
Plain `frostline logs` is the JavaScript console and has none of these lines.

A service that only your app's question started finds no server on the internet for itself. Purchases, sign-in, translation and calendars your
app subscribes to do reach theirs. Web addresses that your app lists as its own (associated domains) are not checked with Apple. iOS's iCloud
service does not start at all: CloudKit answers your app with an error at once. Wallet's does not either: your app is told at once that there are
no passes and that none can be added. The service behind `BADownloadManager` (BackgroundAssets) does not start: your app gets an error,
or no answer at all from a call in the callback form ([more](compatibility.md#what-it-does-not-do)).

**Find and keep files from a run.** Screenshots, recordings and reports stay for a while after a run.

```sh
frostline artifacts list
frostline artifacts save ID home.png
frostline gc --dry-run         # what could be deleted to free disk space
```

## Run many devices

**Give a device a name.** Each name is a separate device with its own app data.

```sh
frostline --device one up MyApp
frostline --device two up MyApp
frostline device list
frostline --device one down
frostline --device two down
```

**Run one script on several devices.**

```sh
frostline run check.ts --device one --device two
```

**Act on several devices from one script.**

```ts
const r = d.all(["one", "two"]).tap("Sign in");
console.log(r.ok, r.failed);
```

How many fit depends on your apps and the machine. [Measured numbers](numbers.md). `frostline limits` shows the caps on your
box, and `frostline usage` shows who ran what.

## What it cannot do

No two apps side by side on the iPad, no iOS version other than 26.5 and [27.2, early](compatibility.md#ios-272-early), no live camera video, no Bluetooth Classic or app-as-peripheral, and no App Store downloads. [What works, app by app](compatibility.md) · [Known issues](../canon/docs/ALPHA-KNOWN-ISSUES.md)
