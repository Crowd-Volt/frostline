# Command reference

<!-- Generated from the catalog by `go test ./cli/frontdocs -run ReferenceFile -update` in canon/go. Do not edit by hand. -->

Every `frostline` command, with the page `frostline help COMMAND` prints. Run the commands on the box. Most print JSON when
piped or with `--json`, and take `--device NAME` to pick a device. [What you can do](../features.md) groups them by task,
with examples.

- [Start](#start): setup, app, up, relaunch, down, device, state
- [Look and touch](#look-and-touch): look, tap, type, key, swipe, gesture, view
- [Wait and check](#wait-and-check): wait, expect, record
- [When things go wrong](#when-things-go-wrong): doctor, logs, autopsy, report, status, gc
- [Tests and agents](#tests-and-agents): test, run, review, mcp
- [Laptops and teams](#laptops-and-teams): connect, serve, token, team
- [More commands](#more-commands): agent-device, appium, artifacts, compare, context, fork, frame, help, live, login, net, rn, scene, simctl, update, version
- [Kit extensions](#kit-extensions)

## Start

### `frostline setup`

```text
Set up the iOS runtime

Get the iOS 26.5 simulator runtime from Apple, check every file, and prepare this machine to run
apps.

Usage
  frostline setup [flags]

Examples
  # download, check and prepare (about 12 min on a 4-CPU VM)
  frostline setup
  # what is installed
  frostline setup --status
  # re-check every file of the installed runtime
  frostline setup --verify --deep
  # one JSON object on stdout, plain progress on stderr (CI, agents)
  frostline setup --json
  # use a runtime you already have
  frostline setup --import-from ~/Downloads/iOS_26.5.dmg
  # iOS 27.2 (early) too, beside iOS 26.5 (23 GB more)
  frostline setup --runtime 27.2
  # take it off again
  frostline setup --runtime 27.2 --remove
  # one file with this machine's prepared runtime
  frostline setup --export /data/fl-state.zst
  # set up from it (no download)
  ssh a cat /data/fl-state.zst | frostline setup --import -

Flags
  --runtime VERSION       another iOS beside iOS 26.5, for example 27.2, which is early (--list
                          names them); then: frostline up APP --runtime VERSION
  --remove                with --runtime VERSION: take that iOS off this machine again, and what a
                          download of it that was cut off left. Your apps, their data and iOS 26.5
                          stay
  --cache-dir DIR         where the runtime lives (default $FROSTLINE_STATE/cache on an installed
                          box)
  --import-from PATH      an existing runtime: .simruntime, RuntimeRoot or an Xcode .dmg (no
                          download)
  --export FILE           write this machine's prepared runtime to FILE (zstd; - for stdout) for
                          --import on another machine
  --import FILE           set up from a --export FILE (- for stdin) instead of downloading; every
                          file is checked against the pinned manifest again
  --force                 set the runtime up again even if one is installed
  --export-image FILE     write this machine's sealed runtime as the kit-pinned read-only squashfs
                          image (needs squashfs-tools), for setting up CI hosts
  --min-free-gb GB        never leave less than this free (default 10; 1 to import an image)
  --list                  iOS builds this kit can set up
  --status                what is installed or in progress
  --verify                re-check the installed runtime (file metadata)
  --deep                  with --verify: re-hash every file (slow)
  --json                  print one JSON object on stdout (default when stdout is not a terminal)
  -v, --verbose           show every step
  -q, --quiet             print only the result and errors
  -y, --yes               never ask (setup asks nothing today; accepted for scripts)
  --no-prewarm            skip the first launch that does this machine's one-time work. The first
                          start of an app then does it: it reads all of iOS once, about 30 s, and
                          again at each start until an app without saved data was started
  --log FILE              write the full log here (default $FROSTLINE_STATE/logs/setup-TIME.log)
  --derive                only (re)build the launch inputs from the installed runtime
  --maps                  get what Apple's maps need for every app on this machine anew (about 50
                          MB); setup does it once by itself
  --xctest-platform PATH  your Xcode (26.6 or later), copied from a Mac: Xcode.app, or its
                          iPhoneSimulator.platform (or that platform's Developer folder); only
                          frostline test needs it
```

### `frostline app`

```text
Add, list and remove apps

Usage
  frostline app COMMAND

Examples
  frostline app add MyApp.app
  frostline app list
  frostline app remove MyApp

Commands
  add     install a simulator build
  list    list installed apps
  remove  remove an added app

See also
  frostline up
  frostline state
```

#### `frostline app add`

```text
Install a simulator build

Usage
  frostline app add [flags] SOURCE

Examples
  frostline app add MyApp.app
  frostline app add ~/Downloads/MyApp.zip
  frostline app add build.tar.gz --name MyApp
  # a build behind a link (a CI job, a build service)
  frostline app add https://ci.example.com/MyApp.tar.gz
  # skip the first launch (it does the app's one-time work)
  frostline app add MyApp.app --no-warm
  # keep every older copy of this bundle id (default: the 2 newest)
  frostline app add MyApp.app --name my-r3 --keep all

Arguments
  SOURCE           MyApp.app, a .zip/.tar.gz holding one, an .ipa, an .xcarchive, or the https://
                   link of such a file (an arm64 iOS simulator build, or a device build not
                   encrypted by the App Store)

Flags
  --name NAME      the name to launch it by (default: the .app name)
  --no-warm        skip the warm-up launch
  --own-localhost  the app's first launch, and those that Frostline makes of it by itself, have a
                   localhost of their own, as with frostline up --own-localhost
  --keep N         older copies to keep for rollback (default 2)
  --force          copy it again even when this build is already added unchanged
  --check          add nothing: say whether this is the build that is added under its name (or
                   --name): `same` true or false
  --shared         refused on a team box: every member adds their own apps

See also
  frostline app add --help-all (every flag in full)
```

#### `frostline app list`

```text
List installed apps

Usage
  frostline app list

Examples
  frostline app list
  frostline app list --json
```

#### `frostline app remove`

```text
Remove an added app

Usage
  frostline app remove TARGET

Examples
  frostline app remove MyApp
  # a build added as alice/MyApp
  frostline app remove alice/MyApp

Arguments
  TARGET  the added app (name, OWNER/NAME, display name or bundle id)
```

### `frostline up`

```text
Start a device with an app

The result includes wall seconds for preparation, device boot, app install, launch, first frame
and settling, plus this launch’s cache admission. Unknown phases are null.

Usage
  frostline up [flags] [TARGET]

Examples
  # an added app, by name
  frostline up "Ice Cubes"
  # iOS Settings (no app needed)
  frostline up settings
  frostline up --app /path/to/MyApp.app
  frostline up MyApp --appearance dark
  # agents: one JSON object
  frostline up MyApp --json
  # every option, including diagnostics
  frostline up --help-all

Arguments
  TARGET                        an added app by name (frostline app list), "settings", or a .app
                                path

Flags
  --minutes N                   session length in wall-clock minutes, 1..1440 (default 23)
  --variant VARIANT             launch variant tokens joined by + (ALPHA-KNOWN-ISSUES.md names the
                                ones to try)
  --profile {warm,lean}         warm (default) or lean device services
  --time-scale N                deprecated, use frostline frame step: run the device clocks at 1/N
  --scale {1,2,3}               the screen scale the app sees: 1, 2 or 3 (default 3)
  --device-type NAME            device model: an id, a name or WxH (default iphone-17)
  --runtime VERSION             the iOS runtime the device runs, by version (27.2, early) or setup
                                key: one that frostline setup --runtime VERSION set up (frostline
                                setup --list); default: the kit's default runtime
  --app APP                     the path of a simulator .app (or give its name as NAME)
  --dev                         keep the device host up for relaunch --app
  --ui-timeout SECONDS          host seconds to wait for the first screen (default 300)
  --app-arg ARG                 one more launch argument (repeatable)
  --secrets SECRETS             a JSON file of secret values (- for stdin), never printed
  --secret-env VAR=NAME         the app's environment variable VAR = the secret NAME (repeatable)
  --secret-arg NAME             a launch argument from a secret (repeatable)
  --appearance {light,dark}     light or dark mode
  --posture {closed,half,open}  how a phone that folds starts (--device-type iphone-duo)
  --language LANGUAGE           device language, e.g. fr-FR (kept for later launches)
  --locale LOCALE               region format, e.g. fr_FR (default: from --language)
  --timezone ZONE               time zone, e.g. America/New_York (default: yours)
  --date DATE                   start the phone on another date: 2027-12-31, "2027-12-31 23:58" in
                                the phone's time zone, or +3d (m, h, d, w; earlier is --date=-3d).
                                Its clock runs on from there, for the app, iOS and the status bar.
                                This launch only; servers and their certificates keep the real
                                date, so an https call can fail on a date far away
  --status-bar-941              a tidy status bar: 9:41, full bars and battery
  --status-bar-time H:MM        show this time in the status bar, e.g. 9:41
  --auto-allow-alerts           answer permission alerts with Allow (CI)
  --app-logs                    the app's Logger and os_log lines, debug ones too, in frostline
                                logs --native, and its print lines at once in logs --app-stdout,
                                as Xcode's console shows them (default: only NSLog lines come at
                                once; the system log is off in the app)
  --own-localhost               give the app a localhost of its own: it reaches no server of this
                                machine (databases, dev servers, debug ports), only what frostline
                                net forward PORT --localhost opens to it; it sees only the few
                                folders of this machine that it needs, another machine name, and
                                none of this machine's processes (this launch only; for every
                                launch of your account, and the only way for frostline test: touch
                                ~/.config/frostline/own-localhost; default: localhost is this
                                machine, as in Apple's simulator)
  --machine-localhost           the app's localhost is this machine for this launch, where your
                                account asks for a localhost of its own for every launch
  --instant-navigation          pushes, pops and zooms land at once; not for motion
  --from SNAPSHOT               start with a named app-data snapshot
  --label NAME                  a name shown beside the device, this session only
  --private FILE                a private device: only commands with the key in FILE reach it
                                (your file, mode 0600; make one: (umask 077; head -c 32
                                /dev/urandom | base64 > FILE)). Later commands name the file in
                                FROSTLINE_DEVICE_KEY. What its apps save stays private after down,
                                until state clear --all --private. It keeps out other pages,
                                scripts and mistakes, not a program that runs as your account
  --take-over-data SESSION      end the session that holds the app's data, then start
  --clear-state                 erase this app's saved data first (a fresh install)
  --location LOCATION           simulated location LAT,LON (default: none)
  --requires NAMES              launch only if these iOS capabilities are available (as doctor
                                --requires)
  --cpus CPUS                   CPU budget: share (default), auto, all, a list or a count
  --slots N                     with --cpus auto or share: plan for N devices
  --queue [S]                   wait in line up to S seconds (default 600, at most 1800) and start
                                then, instead of being refused busy or full at once: while a phone
                                without a name has the whole machine (or this one has none and
                                others run), while the box is at its CPU knee or start pace (an up
                                without --queue waits 600 s there too), and on a team box whose
                                device slots are full; members take turns, the reply says your
                                place, and leaving (`frostline down`, or the up that waits ending)
                                gives the place up. Put it after APP
  --state RUN:STATE             start at one state of an earlier flow run, RUN:STATE (STATE: a
                                state the flow declares, or a step number): a paused copy of it is
                                resumed, else the run's flow replays to it; the answer's reached
                                says which, and how long it took
  --paused                      with --state: leave the device paused at the state, a copy a later
                                up --state RUN:STATE resumes (in place of a replay)
  --sleep-idle S                let the device sleep once S seconds (1 to 3600) pass without a
                                call, and wake it with the next one: it then uses no CPU while an
                                agent thinks, and its app stands still meanwhile. A script, a
                                recording, a page that shows it, a person who holds it, an open
                                port forward or an app that loads its code from a development
                                server keeps it awake, and so do the first 45 seconds after its
                                start. 0: never (the default). Given to a device that is up, it
                                sets it there. FROSTLINE_SLEEP_IDLE sets it for each up that does
                                not say

See also
  frostline down
  frostline device list
  frostline help first-hour
  frostline up --help-all (every flag in full)
```

### `frostline relaunch`

```text
Restart the app

Usage
  frostline relaunch [flags]

Examples
  frostline relaunch
  frostline relaunch --clear-state

Flags
  --timeout SECONDS         seconds, default 120
  --clear-state             start from the launch-time app data (Maestro clearState): erases this
                            app's saved data, but the running device keeps this app's system
                            caches (map tiles, trust database); for a cold device use frostline up
                            --clear-state
  --app APP                 run this .app build instead (restaged and verified; needs a session
                            with the device host: up --dev). The device jobs and LaunchServices
                            stay up
  --until {first-ui,ready}  return at the first UI frame, or when ready (default)
```

### `frostline down`

```text
Stop the app and device

Usage
  frostline down [flags]

Examples
  frostline down
  # every device of this account, whoever started it, and check that nothing is left
  frostline down --all --wait

Flags
  --timeout SECONDS  seconds, default 240
  --all              stop every device of yours
  --wait             wait until nothing of the device is left
  --session SID      stop only this session

See also
  frostline up
  frostline device list
  frostline down --help-all (every flag in full)
```

### `frostline device`

```text
Your devices and their settings

Usage
  frostline device COMMAND

Examples
  frostline device list
  frostline device rotate landscape-left
  frostline device open-url 'myapp://fixture/list'

Commands
  list           devices, apps and time left
  types          device models and screen sizes
  rotate         turn the device
  posture        fold a phone that folds: closed, half or open
  pause          stop the device where it is
  resume         start a paused device again
  appearance     switch light or dark
  open-url       open a URL on the device
  clipboard      read or set the clipboard
  push           deliver a simulated push notification
  privacy        grant, revoke or reset a permission
  face-id        enroll a face, or answer an app that asks for Face ID
  profile        which of the app's functions use the CPU, and what held its main thread up
  memory         what the app lost in memory, what stays behind, and who holds an object
  location       set a location or a route
  keyboard       use another app's keyboard
  accessibility  text size, contrast, less motion
  media          add photos, videos or contacts
  shake          shake the device
  motion         hold the device at an attitude, or move it, for the app's motion sensors
  camera         show the app's camera a picture, a QR code or a test pattern
  bluetooth      give the device a Bluetooth LE radio with virtual peripherals
  conditions     slow the network or the CPU down, or cut the network
  home           send the app to the background
  foreground     bring the app back
  lock           lock the device
  unlock         unlock the device
  hold           hold the device for a person
  release        end a hold, answer the ask
  ask            ask a person for help
  spawn          run one simulator tool
  trust          trust a root certificate
  untrust        stop trusting a certificate

See also
  frostline up
  frostline status
```

#### `frostline device accessibility`

```text
Text size, contrast, less motion

Usage
  frostline device accessibility [flags]

Examples
  frostline device accessibility --text-size accessibility-extra-large
  frostline device accessibility --contrast on --reduce-motion on
  # as they are now
  frostline device accessibility
  # as on a new device
  frostline device accessibility --text-size large --contrast off --reduce-motion off

Flags
  --text-size SIZE          the size of text: extra-small, small, medium, large (a new device),
                            extra-large, extra-extra-large, extra-extra-extra-large, then
                            accessibility-medium, -large, -extra-large, -extra-extra-large and
                            -extra-extra-extra-large; the names xcrun simctl ui content_size takes
  --contrast {on,off}       Increase Contrast
  --reduce-motion {on,off}  Reduce Motion
```

#### `frostline device appearance`

```text
Switch light or dark

Usage
  frostline device appearance [flags] STYLE

Examples
  frostline device appearance dark
  frostline device appearance light --wait 5

Arguments
  STYLE           light or dark

Flags
  --wait SECONDS  seconds to wait for the screen to settle (default 3)

See also
  frostline device appearance --help-all (every flag in full)
```

#### `frostline device ask`

```text
Ask a person for help

Usage
  frostline device ask [flags]

Examples
  # frostline device list shows the need; the reply carries the person's note
  frostline device ask --why 'enter the sign-in code' --wait 300

Flags
  --why TEXT      what a person is needed for (at most 500 characters) (required)
  --wait SECONDS  wait up to SECONDS (at most 540) for a person to give the device back; the reply
                  carries their note
```

#### `frostline device claim`

```text
Take over a session's device

Usage
  frostline device claim SESSION

Examples
  frostline device claim 9f48225f

Arguments
  SESSION  your agent session's id: its own device is a-ID
```

#### `frostline device clipboard`

```text
Read or set the clipboard

Usage
  frostline device clipboard [flags]

Examples
  frostline device clipboard
  frostline device clipboard --set 'https://example.com/invite/42'
  printf '%s\n' "$CODE" | frostline device clipboard --set -

Flags
  --set TEXT  put TEXT on the clipboard instead of reading it (- reads one line from stdin; ''
              empties it)
```

#### `frostline device foreground`

```text
Bring the app back

Usage
  frostline device foreground

Examples
  # after device home
  frostline device foreground
```

#### `frostline device hold`

```text
Hold the device for a person

Usage
  frostline device hold [flags]

Examples
  # an agent's calls on b fail with person-driving until device release or 60 s
  frostline --device b device hold --seconds 60 --owner L1

Flags
  --seconds S  how long the hold lasts unless renewed, at most 600 (default 60)
  --owner ID   whose hold: a release that names another owner leaves this one alone (the live
               canvas's lease)
  --if-free    hold only when nobody else holds the device (free, lapsed, or already this
               owner's): never take it from another person
```

#### `frostline device home`

```text
Send the app to the background

Usage
  frostline device home [flags]

Examples
  # the app goes to the background; device foreground brings it back
  frostline device home
  # background, then foreground after 3 s
  frostline device home --for 3

Flags
  --for SECONDS  bring the app back after SECONDS (at most 120) and wait for its next frame
```

#### `frostline device keyboard`

```text
Use another app's keyboard

Usage
  frostline device keyboard CHANGE [ID]

Examples
  frostline device keyboard list
  frostline device keyboard add org.example.app.keyboard
  frostline device keyboard remove org.example.app.keyboard

Arguments
  CHANGE  add (enable a keyboard), remove (disable it) or list (the keyboards of the apps this
          session ran, and the device's enabled ones) One of: add, remove, list.
  ID      the keyboard extension's bundle id, for add and remove (list names them)
```

#### `frostline device list`

```text
Devices, apps and time left

Usage
  frostline device list [flags]

Examples
  frostline device list --json
  frostline device list --all
  # what one of them shows
  frostline --device NAME look

Flags
  --all      also ended and failed sessions and the runtime's own background device
  --private  also the names, states and ages of private devices (up --private), which are only
             counted otherwise; their key shows the rest
```

#### `frostline device location`

```text
Set a location or a route

Usage
  frostline device location [flags] CHANGE [POINTS]

Examples
  frostline device location set 37.3346,-122.0090
  # a southern latitude: -- first
  frostline device location set -- -33.8688,151.2093
  frostline device location route "37.3346,-122.0090 37.3317,-122.0302" --speed 15
  # a recorded track, at its own average speed
  frostline device location route trip.gpx
  frostline device location clear

Arguments
  CHANGE       set (one point), route (points in order, at --speed) or clear (no simulated
               location) One of: set, route, clear.
  POINTS       LAT,LON for set; "LAT,LON LAT,LON ..." (one argument, 2 to 100 points) or a file
               trip.gpx for route

Flags
  --speed M/S  metres a second along a route (default 20)
```

#### `frostline device lock`

```text
Lock the device

Usage
  frostline device lock

Examples
  # the app sees the device lock; device unlock brings it back
  frostline device lock
```

#### `frostline device media`

```text
Add photos, videos or contacts

Usage
  frostline device media CHANGE FILE...

Examples
  frostline device media add beach.jpg clip.mov
  frostline device media add people.vcf

Arguments
  CHANGE  add: put the files into the device's photo library (images and videos) and contacts
          (vCards), as xcrun simctl addmedia does One of: add.
  FILE    up to 12 files: JPEG, PNG, GIF or HEIC images, MOV or MP4 videos, vCard (.vcf) contacts
```

#### `frostline device open-url`

```text
Open a URL on the device

Usage
  frostline device open-url [flags] URL

Examples
  frostline device open-url 'myapp://fixture/list'

Arguments
  URL             the URL to open (a custom scheme or https)

Flags
  --wait S        wait up to S s (0.1-20; default 4) for a new frame
  --no-universal  open an https link in Safari even when the app claims its domain (applinks:)
```

#### `frostline device pause`

```text
Stop the device where it is

Usage
  frostline device pause

Examples
  frostline device pause
```

#### `frostline device posture`

```text
Fold a phone that folds: closed, half or open

Usage
  frostline device posture [flags] STATE

Examples
  frostline device posture closed
  frostline device posture half

Arguments
  STATE     closed (the outer screen), half or open (the inner one), on a phone with two screens
            such as iphone-duo One of: open, half, closed.

Flags
  --motion  show the fold as it is seen on the phone, 0.7 to 2 s; else the end at once. A
            recording always has it
```

Needs a phone that folds: `--device-type iphone-duo`, on the iOS made for it ([how](../compatibility.md#iphone-duo)).

#### `frostline device privacy`

```text
Grant, revoke or reset a permission

Usage
  frostline device privacy CHANGE BUNDLE SERVICE

Examples
  frostline device privacy grant org.example.app camera
  frostline device privacy reset org.example.app all

Arguments
  CHANGE   grant (allowed), revoke (denied) or reset (not determined: the app asks again) One of:
           grant, revoke, reset.
  BUNDLE   the bundle id of the app that is up
  SERVICE  the permission, or all: calendar, camera, contacts, location, location-always,
           media-library, microphone, motion, notifications, photos, photos-add, reminders, siri,
           speech, tracking One of: all, calendar, camera, contacts, location, location-always,
           media-library, microphone, motion, notifications, photos, photos-add, reminders, siri,
           speech, tracking.
```

#### `frostline device push`

```text
Deliver a simulated push notification

Usage
  frostline device push [flags] BUNDLE [PAYLOAD]

Examples
  frostline device push org.example.app payload.json

Arguments
  BUNDLE               the bundle id of the app that is up
  PAYLOAD              an APNs JSON file, or -

Flags
  --payload-text TEXT  the payload, inline (it is in the command line, which other users of the
                       box may see: use a file or - for anything private)
  --wait S             for an aps.content-available push, wait up to S s (0.1-30; default 10) for
                       the app's completion handler
```

#### `frostline device release`

```text
End a hold, answer the ask

Usage
  frostline device release [flags]

Examples
  # the agent's d.device.ask answers with the note
  echo 'signed in with the code' | frostline --device b device release --note-stdin

Flags
  --note-stdin            read the note from stdin: one line of what you did (at most 500
                          characters), the answer to the agent's open d.device.ask; never on the
                          command line or in a log
  --owner ID              end the hold only if it is this owner's: a later person's hold stays
  --via {host,grant,cli}  where the person gave it back: host (the box's canvas), grant (a
                          take-over link) or cli (default)
```

#### `frostline device resume`

```text
Start a paused device again

Usage
  frostline device resume

Examples
  frostline device resume
```

#### `frostline device rotate`

```text
Turn the device

Usage
  frostline device rotate ORIENTATION

Examples
  frostline device rotate landscape-left
  frostline device rotate portrait
  # UIDeviceOrientation
  frostline device rotate 4

Arguments
  ORIENTATION  portrait, landscape-left, landscape-right, upside-down... (required)

See also
  frostline device rotate --help-all (every flag in full)
```

#### `frostline device shake`

```text
Shake the device

Usage
  frostline device shake

Examples
  # a development build opens its dev menu
  frostline device shake
```

#### `frostline device spawn`

```text
Run one simulator tool

run one simulator command-line tool on an up device

Usage
  frostline device spawn [flags] [PROGRAM] ARGS...

Examples
  frostline device spawn -- /usr/bin/xmllint --version
  frostline device spawn --same-path build/tools -- "$PWD/build/tools/mytool" --version

Arguments
  PROGRAM                   a runtime path, or a file below a --same-path folder
  ARGS                      the program's arguments (after --)

Flags
  --same-path HOST[=GUEST]  show the folder HOST inside the device, at its own path or at GUEST
                            (repeatable)
  --same-path-rw            the tool may write the --same-path folders: what it adds or changes
                            comes back below --evidence-dir
  --evidence-dir DIR        where the written files go: DIR/same-path/N/, N counting --same-path
                            from 0
  --env K=V                 extra environment for the tool
  --timeout SECONDS         kill the tool after SECONDS seconds (exit 124), 1 to 7200 (default
                            1800)
  --check                   exit 0 when a device is up and ready to run a tool, 125 when not
```

#### `frostline device trust`

```text
Trust a root certificate

Usage
  frostline device trust CERTIFICATE

Examples
  # trust a local CA (PEM or DER) on this device's later launches
  frostline device trust lab-ca.pem

Arguments
  CERTIFICATE  a certificate file (PEM or DER)
```

#### `frostline device types`

```text
Device models and screen sizes

Usage
  frostline device types

Examples
  frostline device types --json
```

#### `frostline device unlock`

```text
Unlock the device

Usage
  frostline device unlock

Examples
  # after device lock
  frostline device unlock
```

#### `frostline device untrust`

```text
Stop trusting a certificate

Usage
  frostline device untrust [flags] [CERTIFICATE]

Examples
  # the root whose sha256 starts with these hex digits (`frostline status` lists them)
  frostline device untrust 8ddf7ef4
  frostline device untrust lab-ca.pem
  frostline device untrust --all

Arguments
  CERTIFICATE  a certificate file, or 8+ hex digits of its sha256

Flags
  --all        every root added to this device
```

### `frostline state`

```text
Kept app data and snapshots

Usage
  frostline state COMMAND

Examples
  frostline state list
  frostline state save signed-in --app MyApp
  frostline state push MyApp vault.kdbx

Commands
  list     kept data and snapshots
  clear    erase an app's kept data
  save     save app data as a snapshot
  restore  restore a snapshot
  rm       delete a snapshot
  push     put files into an app

See also
  frostline app
  frostline up
```

#### `frostline state clear`

```text
Erase an app's kept data

Usage
  frostline state clear [flags] [APP]

Examples
  # erase one app's data on this device
  frostline state clear "Ice Cubes"
  frostline --device d2 state clear --all

Arguments
  APP              the app (added name, bundle id or .app path)

Flags
  --all            every app's data on this device
  --keep-keychain  keep the app's keychain items (as a Mac simulator reinstall does)
  --private        with --all: end a private device (up --private) and erase all it saved, with
                   its key or without; no key opens the records of its runs any more
```

#### `frostline state list`

```text
Kept data and snapshots

Usage
  frostline state list

Examples
  frostline state list
  frostline state list --json
```

#### `frostline state push`

```text
Put files into an app

Usage
  frostline state push [flags] APP SOURCE [DEST]

Examples
  # Documents/vault.kdbx (On My iPhone > KeePassium)
  frostline state push KeePassium vault.kdbx
  # On My iPhone (the document picker lists it)
  frostline state push Delta game.nes --to files
  frostline state push MyApp seed.json "Library/Application Support/seed.json" --to home

Arguments
  APP                          the app (added name, bundle id or .app path)
  SOURCE                       a file or folder (- = a tar on stdin)
  DEST                         the name or relative path inside the place (end with / for a
                               folder); default SOURCE's name

Flags
  --to {documents,files,home}  documents (default), files (On My iPhone) or home
```

#### `frostline state restore`

```text
Restore a snapshot

Usage
  frostline state restore NAME

Examples
  frostline state restore signed-in

Arguments
  NAME  the snapshot's name
```

#### `frostline state rm`

```text
Delete a snapshot

Usage
  frostline state rm NAME

Examples
  frostline state rm signed-in

Arguments
  NAME  the snapshot's name
```

#### `frostline state save`

```text
Save app data as a snapshot

Usage
  frostline state save [flags] NAME

Examples
  # after frostline down
  frostline state save signed-in --app MyApp

Arguments
  NAME       the snapshot's name (letters, digits, hyphens)

Flags
  --app APP  the stopped app whose data is saved (added name or bundle id)
  --replace  replace a snapshot of this name (default: refuse)
```

## Look and touch

### `frostline look`

```text
Read the screen

Usage
  frostline look [flags]

Examples
  frostline look --json
  frostline look --image --json
  frostline look --zoom "Continue" --json
  frostline look --out evidence.png --scale native
  # every node with its class and frame
  frostline look --raw --json

Flags
  --image                  include the image inline in JSON (the presented 1x frame; --scale
                           native: 3x)
  --now                    read the screen as it is now: do not wait for the last input's screen
                           to settle (a live view's read; the reply's frame says which
                           presentation it is, seq, and how long ago the screen changed,
                           presented_ms_ago)
  --out PATH               save the screen as a PNG here (- for stdout)
  --scale {1,native}       the image's scale: 1 (default) or native
  --diff                   say which labels came and went since the last look
  --zoom LABEL|ID|x,y,w,h  include one small native 3x crop inline in JSON
  --labels N               label limit (default 50; 0 skips the tree)
  --all-labels             list every label (lifts the limit of 50)
  --raw                    the whole accessibility tree, with classes and frames
  --only {buttons,fields,text,all}
                           short rows with refs for buttons, fields or text
  --compare PNG            check the screen against this baseline PNG (saved by look --out); exit
                           1 when it differs
  --tolerance N            --compare: a pixel differs when R, G or B differs by more than N
                           (0-255, default 0)
  --threshold PCT          --compare: pass while at most this percent of the compared pixels
                           differ (default 0)
  --mask AREA              --compare: leave this part out: X,Y,W,H in points, status-bar or
                           home-indicator (repeatable)
  --mask-label LABEL       --compare: leave out the element with this label (repeatable)
  --diff-out PNG           --compare: save the screen dimmed, with the changed pixels in red, here
  --audit                  check the screen's accessibility: controls with no label, labels that
                           are no words, touch targets under 44 x 44 points, weak contrast,
                           controls hidden from VoiceOver; exit 1 when it finds an error or could
                           not read all of the screen. It cannot see cut-off text or text that
                           does not grow

See also
  frostline tap
  frostline wait
  frostline look --help-all (every flag in full)
```

### `frostline tap`

```text
Tap a label or a point

Usage
  frostline tap [flags] [TARGET] [Y]

Examples
  # the element with that label
  frostline tap "Settings"
  frostline tap "Sign" --contains --wait 5
  frostline tap 200 400
  # long press
  frostline tap 200 400 --hold-ms 600
  # one picture with 8 frames of what happens next
  frostline tap "Open" --frames 8 --out open.png
  # a slider, switch, stepper or picker
  frostline tap "Volume" --set 80%
  # a ui-tree label first, else OCR of the frame
  frostline tap --text "Continue"
  # a ref from look --only or the last action; fails closed when stale
  frostline tap @e2~s1

Arguments
  TARGET                    the label to tap, a ref (@e2~s1), or the point's X
  Y                         the point's Y

Flags
  --hold-ms MS              press length in ms of app time (default 40: two frames and more)
  --count {1,2}             2: a double tap, both taps in one gesture so UIKit sees them as one
  --text TEXT               tap this visible text (a label, else OCR)
  --contains                with a label or --text: it may be part of a longer label or line
  --index N                 which match, when several show it (0 = first)
  --wait SECONDS            keep looking for the label up to SECONDS app seconds
  --scroll N                scroll up to N pages looking for the label (default 0)
  --settle                  wait in the call for the screen to settle
  --frames N                film what the tap sets off: one picture with N of the frames (2 to
                            24), in order, each with its time. The app is stepped frame by frame
                            until the screen stands still (2 s at most), so none is missed on a
                            busy machine; it takes 5 to 20 s. Needs --out
  --out FILE                with --frames: save the picture here (PNG)
  --set VALUE               bring the slider, switch, stepper or picker that the label names to
                            this value, with real touches, and read it back; of a picker with
                            several wheels once for each, from the left (- leaves one as it is)

Expect
  Fail (exit 16, with a screenshot) unless this holds after the input.
  --expect-visible LABEL    this label is on screen afterwards (repeatable)
  --expect-gone LABEL       this label is no longer on screen afterwards (repeatable)
  --expect-change           the screen changed (pixels) after the action
  --expect-contains         labels match as substrings
  --expect-timeout SECONDS  app seconds to wait for it (default 10); wall:SECONDS = host seconds
  --step STEP               a name for this step in the failure (default "step")

Settle
  An action returns when it took effect; the next look or action waits for the screen to settle;
  --settle to wait inside the call.
  --only {buttons,fields,text,all}
                            return compact screen rows of the selected roles and what changed
  --strict                  exit 18 (no-effect) when neither the screen nor the tree changed

See also
  frostline look
  frostline expect
  frostline tap --help-all (every flag in full)
```

### `frostline type`

```text
Type into the focused field

Usage
  frostline type [flags] [TEXT]

Examples
  # letter for letter: the keyboard corrects none of it
  frostline type "hello"
  frostline type "hello" --via hid
  # tap the field if it has no focus, type, press return
  frostline type "hello" --into "Message" --submit
  # what was in the field is replaced
  frostline type "new" --into "Name" --clear
  # @e3~s1 is a field ref from look --only or the last action
  frostline type @e3~s1 "hello"
  frostline type --secret --into Password --submit < password.txt
  # from stdin; never echoed or logged
  frostline type --secret < password.txt

Arguments
  TEXT                      the text (or --secret)

Flags
  --via {hid,text}          keys or paste
  --no-verify               no read-back
  --secret                  read the text from stdin; never echo or log it
  --into LABEL              the field to type into, by its label
  --into-wait S             with --into: seconds to wait for the label (default 5)
  --submit [KEY]            press KEY (default return) after the text
  --clear                   replace what is in the field
  --settle                  wait in the call for the screen to settle
  --no-check                skip the accessibility-tree check that the field received the text

Expect
  Fail (exit 16, with a screenshot) unless this holds after the input.
  --expect-visible LABEL    this label is on screen afterwards (repeatable)
  --expect-timeout SECONDS  app seconds to wait for it (default 10); wall:SECONDS = host seconds

See also
  frostline key
  frostline tap
  frostline type --help-all (every flag in full)
```

### `frostline key`

```text
Press a key, or go back

Usage
  frostline key [flags] [KEY]

Examples
  frostline key return
  frostline key left --hold-ms 800
  # the navigation bar's back button, else the left-edge swipe
  frostline key back
  # hide the keyboard; key return would submit
  frostline key dismiss
  frostline key ctrl+left
  # stays down until: frostline key --up up | --up all
  frostline key --down up
  # accelerate, steer left for 0.8 s
  frostline key --timeline 'up@0-3000,left@1000-1800'

Arguments
  KEY                       a key or chord: return, escape, ctrl+left, f1, a-z...; back goes back;
                            dismiss hides the keyboard

Flags
  --count N                 press it N times (default 1)
  --hold-ms N               keep the key (or chord) down this many ms of app time
  --down                    press and leave down
  --up                      release (NAME all = every key held with --down)
  --timeline SPEC           KEY@START-END[,...] in ms or s, one schedule (overlapping holds)
  --settle                  wait in the call for the screen to settle
  --allow-occluded          with back: tap a covered back control anyway

Expect
  Fail (exit 16, with a screenshot) unless this holds after the input.
  --expect-visible LABEL    this label is on screen afterwards (repeatable)
  --expect-timeout SECONDS  app seconds to wait for it (default 10); wall:SECONDS = host seconds

See also
  frostline type
  frostline help time
  frostline key --help-all (every flag in full)
```

### `frostline swipe`

```text
Swipe between two points

Usage
  frostline swipe [flags] [X1] [Y1] [X2] [Y2] [MS]

Examples
  # scroll down
  frostline swipe 200 700 200 200
  # hold, drag, then keep it there
  frostline swipe 105 165 186 110 500 --hold-ms 300 --after 15s
  # two fingers scroll
  frostline swipe 200 600 200 200 --fingers 2
  # scroll down by most of a page
  frostline swipe --toward up

Arguments
  X1                         start x
  Y1                         start y
  X2                         end x
  Y2                         end y
  MS                         duration in ms of app time (default 300), or 4s

Flags
  --curve {ease,linear,pan}  linear (default), ease or pan
  --hold-ms N                hold still this long at X1 Y1 first (a drag)
  --after DUR                with --hold-ms: keep the finger at X2 Y2 this long before lifting
  --fingers 2|3              2 or 3 fingers (default 1)
  --toward {down,left,right,up}
                             the way the finger goes, in place of the points: up, down, left or
                             right through the middle of the screen, slowing to a stop, so that a
                             list moves by most of a page
  --settle                   wait in the call for the screen to settle

Expect
  Fail (exit 16, with a screenshot) unless this holds after the input.
  --expect-visible LABEL     this label is on screen afterwards (repeatable)
  --expect-timeout SECONDS   app seconds to wait for it (default 10); wall:SECONDS = host seconds

See also
  frostline gesture
  frostline help time
  frostline swipe --help-all (every flag in full)
```

### `frostline gesture`

```text
Pinch, rotate or drag

Usage
  frostline gesture [flags] KIND [VALUES...]

Examples
  # zoom in at the point
  frostline gesture pinch 201 437 1.5
  frostline gesture pinch 201 437 0.5 --ms 800
  frostline gesture drag 105 165 186 110 --hold-ms 800
  # two fingers turn a quarter turn clockwise
  frostline gesture rotate 201 437 90
  frostline gesture multitouch paths.json
  frostline gesture multitouch --plan-json '[[[0,150,400],[300,90,400]],[[0,250,400],[300,310,400]]]'

Arguments
  KIND                      pinch, drag, rotate or multitouch (required)
  VALUES                    the kind's points, or a paths file (- for stdin)

Flags
  --ms MS                   pinch and rotate: duration (default 600 ms)
  --hold-ms N               drag: hold still this long first (default 1000)
  --distance PT             rotate: points between the two fingers (default 120)
  --plan-json JSON          multitouch: the plan as JSON
  --settle                  wait in the call for the screen to settle

Expect
  Fail (exit 16, with a screenshot) unless this holds after the input.
  --expect-visible LABEL    this label is on screen afterwards (repeatable)
  --expect-timeout SECONDS  app seconds to wait for it (default 10); wall:SECONDS = host seconds

See also
  frostline swipe
  frostline tap
  frostline gesture --help-all (every flag in full)
```

### `frostline view`

```text
Your devices in a browser

Starts this account's browser view, if it is not running, and prints its link. The page shows
every device of this account, drawn live, with the calls an agent makes on it. Take over a device
to drive it with the mouse and keyboard, and give it back with a note for the agent. The server is
the kit's live.py, run as your systemd user unit frostline-view. It listens on loopback, on a port
of this account's own, and keeps it until --stop. With --device NAME the link opens on that
device.

Usage
  frostline view [--drawn] [--listen ADDR:PORT] [--no-scene] [--new-token] [--json]
  frostline view --keep [--json]
  frostline view --stop

Examples
  frostline view
  frostline --device demo view --keep --json
  frostline view --stop

Flags
  --drawn             draw the devices in the browser from their own layers, sharp at any size,
                      and a list moves under your finger before the device answers; the device's
                      pictures show wherever the drawing does not know, and when the browser
                      cannot draw. A preview: off unless asked for, and a frostline view without
                      it goes back to pictures
  --keep              the link of the page as it runs now, whatever it was started with; a page is
                      started only when none runs. For whoever hands the link to somebody, such as
                      an agent when its work is done
  --listen ADDR:PORT  listen here instead: loopback or the tailnet (100.64.0.0/10) only, since the
                      page is plain HTTP (a LAN address is refused); PORT 0 takes any free one.
                      The page stays there until --stop or another --listen
  --no-scene          pictures only: the server cannot be asked for a drawn view either
  --new-token         make a new token; every open page and every link given out ends
  --stop              stop the server
  --json              print {url, listen, scene, reach, opens}, and drawn: true with --drawn.
                      reach is this-machine or tailnet, and opens says in words who can open the
                      link; wider is the command that makes it open in your tailnet, when this
                      machine is in one

The link
  The link holds your token, after #, so the browser never sends it in a request line. Anyone with
  the link can see and drive your devices: keep it like an ssh key. The browser's history may keep
  it too. It is printed to this terminal only, never to the server's journal, and only once this
  account's own server holds the port; the page sends the token only to a server that first proves
  it holds it. From a laptop, forward the port: ssh -N -L PORT:127.0.0.1:PORT you@BOX, then open
  the link there. Share one device for an hour from the page itself (Share access).

See also
  frostline help look
```

## Wait and check

### `frostline wait`

```text
Wait for a label or stillness

Usage
  frostline wait [flags] [LABEL]

Examples
  frostline wait "Done" --timeout 10
  frostline wait "Loading" --gone
  # the node now, or not-found
  frostline wait "Settings" --timeout 0
  frostline wait --still --ms 500
  frostline wait --for ready --timeout 120
  frostline wait --for device-gone
  frostline wait --for cache-ready --timeout 1800
  frostline wait --for quiet --hold 180 --timeout 1200
  frostline wait --for run-done agent-20261117T224057-961439950
  frostline wait --for file /var/tmp/out/done.json --timeout 600

Arguments
  LABEL               wait until this label is on screen (or gone)

Flags
  --gone              with LABEL: wait until no visible node has the label
  --allow-unread      with --gone: the label counts as gone although a part of the app was not
                      read (it answered too slowly, one look had no time for it, or the screen has
                      more than one read keeps); without this --gone waits on, and fails at the
                      timeout, because the label may be in that part
  --contains          with LABEL: the label may be part of a longer one
  --new               match only labels added since the last action
  --still             wait until the screen stops changing (see --ms)
  --ms MS             with --still: how long the frame must hold (default 1000)
  --whole             with --still: watch every pixel, status bar too
  --or-after S        with --still: give up after S seconds without failing
  --region X,Y,W,H    with --still: watch only this rectangle (repeatable)
  --ignore X,Y,W,H    with --still: ignore this rectangle (repeatable)
  --for CONDITION...  a host condition: ready (exit 8: that start failed), device-gone, quiet,
                      file PATH...
  --timeout SECONDS   seconds to wait (default 10; --still 15; --for 300)
  --hold SECONDS      with --for quiet: stay quiet this many seconds

See also
  frostline expect
  frostline help time
  frostline wait --help-all (every flag in full)
```

### `frostline expect`

```text
Fail unless the screen matches

Usage
  frostline expect [flags]

Examples
  frostline expect --visible "24 events nearby" --timeout 30 --step feed-loaded
  frostline expect --gone "Loading" --timeout 20
  # the same check on an action
  frostline tap 64 230 --expect-change --step open-result

Flags
  --visible LABEL    this label is on screen (repeatable)
  --gone LABEL       this label is not on screen (repeatable)
  --allow-unread     with --gone: the label counts as gone although a part of the app was not read
                     (it answered too slowly, one look had no time for it, or the screen has more
                     than one read keeps); without this --gone fails, because the label may be in
                     that part. With --navigated: the two screens count as different although only
                     that part may differ
  --pixel COND       a colour check, X,Y=RRGGBB (repeatable)
  --change           the screen changes (pixels) from now
  --navigated        another screen than now: most visible labels are different
  --contains         labels match as substrings
  --timeout SECONDS  app seconds (default 10), waited to their end also on a screen that stands
                     still; wall:SECONDS = host seconds
  --step STEP        a name for this step in the failure

See also
  frostline wait
  frostline look
  frostline expect --help-all (every flag in full)
```

### `frostline record`

```text
Record every frame

Usage
  frostline record [flags] OUT

Examples
  # every presented frame + its present time
  frostline record /tmp/take --seconds 10
  # every frame at the app's scale: 3x by default
  frostline record /tmp/take --native --seconds 5 --video
  frostline record /tmp/take --background ... frostline record --stop /tmp/take
  frostline record /tmp/game --seconds 5 --region 0,120,402,600 --video

Arguments
  OUT                the folder for the frames and summary (required)

Flags
  --seconds SECONDS  the longest take, in app seconds (default up to 10)
  --background       return at once; end with frostline record --stop DIR
  --stop             end a --background recording in DIR and print its summary
  --owner PID:START  end the take when this process ends
  --status           what the recording in DIR is doing
  --start-on-motion  start the clock at the first change
  --min-frames K     fewer frames than this is an error (default 1: a still screen is a take)
  --quiet            no progress line on stderr every 2 s (DIR/live.json is still written)
  --element ELEMENT  follow one element and crop to it
  --rect RECT        save a fixed crop x,y,w,h in points throughout the take
  --region REGION    count changed frames in this rectangle
  --scale SCALE      native (default), 1, 2 or 3
  --video            also write video.mp4 (needs ffmpeg)
  --touches          with --video: draw a dot wherever a finger touched the screen, at 60 frames a
                     second
  --native           render every frame at the app's scale (slower)
  --max-mb MB        stop the take after writing this much
  --fps N            keep at most N frames per app second
  --slowmo N         the session must run at --time-scale N; implies --strip and --layers
  --strip            also write DIR/strip.png, a contact sheet at fixed app-time steps
  --strip-every MS   with --strip: one tile every MS of app time (default: 12 tiles)
  --layers           also keep every frame's layer values in DIR/motion: frostline record analyze
                     DIR reads them

See also
  frostline frame
  frostline artifacts
  frostline record --help-all (every flag in full)
```

## When things go wrong

### `frostline doctor`

```text
Check the box, print fixes

Usage
  frostline doctor [flags]

Examples
  # check this machine: the kit, the namespace service, systemd --user, CPUs, disk
  frostline doctor

Flags
  --requires NAMES  check these iOS capabilities instead (push,keychain,...); exit 12 if one is
                    unsupported

See also
  frostline doctor --help-all (every flag in full)
```

### `frostline logs`

```text
The app's logs

Usage
  frostline logs [flags]

Examples
  frostline logs --native --tail 40
  frostline logs --grep Error

Flags
  --js             JS only
  --native         the app's stderr (NSLog, print, crashes)
  --app-stdout     the app process stdout
  --launcher       what the launcher wrote for the run (run-sh.log)
  --service NAME   a device service's stderr; `--service list` names the ones this run has
  --run NAME       a finished run's logs: last, or a run name
  --all            with --native: the runtime's lines too
  --since SECONDS  js only: how many seconds back to show
  --cursor CURSOR  byte offset from a previous call
  --tail N         the last N lines
  --head N         with --run: the first N lines
  --grep GREP      only lines matching this regular expression
  --source {js,native,app-stdout}
                   which log, by the name a script gives it: the same as --js, --native or
                   --app-stdout

See also
  frostline autopsy
  frostline run show
  frostline logs --help-all (every flag in full)
```

### `frostline autopsy`

```text
Explain a failed run

Usage
  frostline autopsy [flags]

Examples
  frostline autopsy --json
  frostline autopsy --run last --json
  frostline --device d2 autopsy --json

Flags
  --run RUN  a run name, a run folder or last (default)

See also
  frostline logs
  frostline report
  frostline autopsy --help-all (every flag in full)
```

### `frostline report`

```text
A bug bundle to send us

Usage
  frostline report [flags]

Examples
  frostline report
  frostline report --run DIR
  frostline report --run SID --out /tmp --max-mb 25

Flags
  --run RUN      a run directory or session id (default: the last session)
  --out OUT      write the bundle into this directory (default: .)
  --max-mb MB    bundle size cap in MB (default 25)
  --shots N      how many screenshots to include (default 6)
  --redact FILE  optional JSON file of extra secret values to redact

See also
  frostline autopsy
  frostline doctor
```

### `frostline status`

```text
What is running now

Usage
  frostline status

Examples
  frostline status --json
```

### `frostline gc`

```text
Free disk space

Usage
  frostline gc [flags]

Examples
  frostline gc --dry-run
  frostline gc --dry-run --older-than 24 --keep 5
  frostline gc --yes
  # the oldest records first until 60 GB are free
  frostline gc --dry-run --free-to 60
  # keep a run for good; names also in STATE/gc-pins.json; FROSTLINE_GC_PIN pins for one gc
  touch RUN/PINNED

Flags
  --dry-run             list what would go (the default without --yes)
  --yes                 remove what is listed
  --snapshots           with --yes: also remove stale snapshots
  --snapshot-days DAYS  an app-data snapshot older than this is stale (default 30)
  --older-than HOURS    only records older than this many hours (default 72)
  --keep N              always keep the newest N of each kind (default 20)
  --free-to GB          also remove the previous kit's shared cache and the oldest records until
                        this many GB are free

See also
  frostline gc --help-all (every flag in full)
```

## Tests and agents

### `frostline test`

```text
Run XCTest bundles or flows

Usage
  frostline test COMMAND

Examples
  frostline test xctest path/to/test-products --list --json
  frostline test flow flows/login.yaml
  # what you just did, as a flow
  frostline test save login.yaml

Commands
  xctest  run an XCTest bundle
  flow    run a flow file
  save    write down what was just done on the device, as a flow
```

#### `frostline test flow`

```text
Run a flow file

Usage
  frostline test flow [flags] FILE

Examples
  # its fixtures up, the app up, steps, down
  frostline test flow flows/enteauth.json --app "Ente Auth"
  # the app that is up now (no up/down)
  frostline test flow flows/enteauth.json --live
  # values for {"secret": "FIXTURE.KEY"} steps (stdin: -)
  frostline test flow flows/x.json --app X --secrets s.json
  # check the file only
  frostline test flow flows/x.json --dry-run
  # a Maestro subset flow on the live session
  frostline test flow login.yaml

Arguments
  FILE                    a scoreboard flow (.json steps; run by the scoreboard next to it, see
                          docs/agent/SKILL.md), a Maestro subset flow (.yaml), or a folder of
                          Maestro flows: a suite, chosen as Maestro chooses them (its config.yaml
                          flows: globs and tags; see --devices)

Flags
  --output OUTPUT         directory for screenshots and report.json (default
                          RUN/flows/<name>-<time>; .json:
                          scoreboard/results/flows/<time>-flow-<name>)
  --dry-run               check the file against the supported subset only
  --strict                .yaml: an input step (tapOn, swipe, inputText, pressKey, back...) that
                          leaves the screen unchanged fails the flow at that step (no effect)
                          instead of passing; optional steps are exempt
  --app APP               added app name or authorized .app path; a YAML flow needs it unless that
                          app is already running (appId asserts identity)
  --live                  .json: run on the app that is up now (no up, no down)
  --status-bar-time H:MM  show the time as typed, for example 9:41 or 09:41. App clocks, signal,
                          battery and the date in an iPad's bar are independent.
  --secrets SECRETS       .json: JSON {"FIXTURE.KEY": value} for the flow's secret steps ("-" =
                          stdin); never printed
  --no-fixtures           .json: do not start the flow's fixtures (your own servers)
  -e, --env KEY=VALUE     .yaml: a ${KEY} value (Maestro -e); overrides the flow's env. Put
                          secrets in --env-file instead (a command line is visible to other
                          processes)
  --env-file FILE         .yaml: KEY=VALUE lines from a mode-600 file of yours (secrets: never
                          printed; redacted in the report)
  --app-id BUNDLE-ID      .yaml: the flow's appId names this session's app (a dev build with
                          another bundle id)
  --devices N             a suite (FILE is a folder): run its flows on N of your devices (1-8,
                          default 1), all brought up at once, each running flows as soon as it is
                          up, in parallel, longest first; writes junit.xml, summary.json and
                          summary.txt to --output. Exit 0 all passed, 11 a flow failed
  --config FILE           a suite: the Maestro workspace config whose flows: globs and
                          includeTags/excludeTags choose the flows (default FOLDER/config.yaml;
                          without one, the folder's top-level flows)
  --include-tags TAGS     a suite: only flows with one of these tags (TAG,TAG; repeat it for
                          more), added to the config's includeTags
  --exclude-tags TAGS     a suite: no flow with one of these tags (TAG,TAG; repeat it for more),
                          added to the config's excludeTags
  --pin GLOB              a suite: flows matching GLOB (a path in the folder) run on the first
                          device to come up, one after another, after its other flows (flows that
                          share fixture state); a pin orders flows the config chooses, and one
                          that matches none of them is refused
  --timings FILE          a suite: a previous run's summary.json; its flow times put the longest
                          flows first
  --device-type NAME      a suite: the phone each of its devices is, as frostline up --device-type
                          (iphone-duo-closed, iphone-air; list: frostline device types)
  --runtime VERSION       a suite: the iOS each of its devices runs, as frostline up --runtime
  --adopt-up              a suite: a device of yours that is already up and ready (this job
                          started it during its build) is moved to the app's new build with
                          relaunch --app, or taken down and up again, instead of being refused as
                          busy. Pass it only in the job that started those devices
  --until STATE           run only the flow's top-level steps up to STATE (a takeScreenshot's
                          name) or step N, then stop with the device there
```

#### `frostline test xctest`

```text
Run an XCTest bundle

Usage
  frostline test xctest [flags] TARGET

Arguments
  TARGET                      the test products directory (with the .xctestrun) or the .app /
                              .xctest in it

Flags
  --xctestrun FILE            the .xctestrun file (default: the only one next to TARGET)
  --target TARGET             TestTarget (BlueprintName) when the .xctestrun has several
  --name NAME                 the name of this test run (its results are RUNS/NAME.test); default
                              test-<UTC time>-<random>
  --replace                   with --name: run again under a name that was used before (its old
                              results are removed)
  --minutes N                 bound of each iteration: wall-clock minutes, 1..1440 (default 10)
  --max-iterations N          relaunches after a crash or hang (each skips started tests)
  --max-tests-per-session N|auto
                              run the bundle in sessions of N tests (auto: sized from the measured
                              per-test time to end before --minutes); one summary and JUnit file
                              for all of them. Swift Testing @Test functions are not split
  --no-progress-retries N     relaunch up to N times in a row when an iteration started no new
                              test (a host crash that lands between tests); progress resets the
                              count. 0 = stop at the first such iteration
  --retry-tests-on-failure    run the tests that failed or crashed again, in a fresh start of the
                              app, as xcodebuild does; one that passes then is flaky: named in
                              every result, and no failure of the run
  --test-iterations N         with --retry-tests-on-failure: the most runs of one test, the first
                              one included (2 to 20, else 3)
  --keep-products             keep the copy of the products the run makes (frostline-apps/xct-*);
                              removed by default
  --test-hang SECONDS         a test with no result line after this many seconds is stopped (0 =
                              off)
  --time-scale N              deprecated: device clocks at 1/N (frostline up --time-scale);
                              --test-hang and the stall bound are app seconds
  --status-bar-time H:MM      show the time as typed, for example 9:41 or 09:41. App clocks,
                              signal, battery and the date in an iPad's bar are independent.
  --stall SECONDS             stop when the test process printed no suite line after this many
                              seconds
  --junit FILE                JUnit XML output path (default RUN.test/junit.xml)
  --only CLASS[/TEST]         run only this test class or test (repeatable), as xcodebuild
                              -only-testing; in place of the tests the .xctestrun names. A Swift
                              Testing test is 'SUITE/TEST(LABEL:)', as summary.json writes it
  --variant VARIANT           diagnostic launch variant tokens (as up; e.g. a bisect core-<name>)
  --reduce-motion [{on,off}]  Settings > Accessibility > Motion > Reduce Motion for this device;
                              kept for later launches until set again, as on a simulator
  --non-blinking-cursor [{on,off}]
                              Settings > Accessibility > Motion > Prefer Non-Blinking Cursor for
                              this device; kept for later launches until set again, as on a
                              simulator
  --autocorrect [{on,off}]    Settings > General > Keyboard > Auto-Correction (on by default;
                              --autocorrect off turns it off) for this device; kept for later
                              launches until set again, as on a simulator
  --prediction [{on,off}]     Settings > General > Keyboard > Predictive Text (on by default;
                              --prediction off turns it off) for this device; kept for later
                              launches until set again, as on a simulator
  --language LANGUAGE         the device language for the run, e.g. fr-FR (as frostline up
                              --language; default en-US on a new device). XCUIApplication
                              launchArguments -AppleLanguages still win in the app, as on the Mac
  --locale LOCALE             the device region format, e.g. fr_FR (as frostline up --locale)
  --device-type NAME          device screen size and identity (as frostline up --device-type;
                              list: frostline device types)
  --runtime VERSION           the iOS to test on, by version, as frostline up --runtime (default:
                              the kit's default iOS)
  --same-path HOST[=GUEST]    also show this host directory at its own path inside the device
                              (e.g. the project source a test reads)
  --same-path-rw              the test may write in the --same-path folders; the files it adds or
                              changes come back in the test's folder (test_dir) under
                              same-path/N/, N counting --same-path from 0. Your folders are not
                              changed
  --no-same-path              products at their map only
  --list                      print the bundle's test identifiers (Class/method) and the ones the
                              .xctestrun selects, without running anything (unit and UI bundles)
  --clear-state               erase the test host app's saved data on this device first (a fresh
                              target app)
  --keychain                  with --clear-state: also delete the host app's keychain items (the
                              default)
  --keep-keychain             with --clear-state: keep the host app's keychain items
  --force                     with --clear-state: also delete a group container another installed
                              app on this device uses (default: keep it, warn)
  --cpus CPUS                 CPU budget: share (the device default: the host CPUs shared, less
                              any a --cpus N device holds; pools sized to the fair share), auto (a
                              fair block of the host CPUs; live devices are re-split), all, a list
                              like 0-2,5, or a count N (N dedicated CPUs, never re-split: use it
                              for motion and timing reviews). The JSON states the budget as
                              app_cpus
  --slots N                   with --cpus auto: split the host into at least N blocks; with share:
                              size the pools for N devices (default: live devices + 1;
                              FROSTLINE_DEVICE_SLOTS)
  --enable-code-coverage      write which lines the tests reached: lcov.info and coverage.profdata
                              in --output, for products of xcodebuild build-for-testing
                              -enableCodeCoverage YES; takes LLVM's llvm-profdata and llvm-cov on
                              this machine
  --devices N                 run the suite on N of your devices at once (1-8, default 1): each
                              takes whole test classes, a device that is done takes the next ones;
                              one junit.xml, summary.json and summary.txt in --output. Exit 0 all
                              passed, 1 a test failed or has no result
  --shard I/N                 run part I of N of the suite, for one job of a CI matrix: the same
                              products (and --timings) give the same parts on every machine, and
                              each test is in one of them; with --devices, on that many devices
  --timings FILE              with --devices or --shard: the summary.json of an earlier run; its
                              times share out the classes evenly (default: by their number of
                              tests)
  --output DIR                with --devices, --shard or --enable-code-coverage: directory for the
                              results (default frostline-test-<time> here)
```

### `frostline run`

```text
Run a script, or show runs

In a saved check, the app under test is already running: omit d.up and d.down. A check that has to
begin on the first screen begins with d.relaunch(), or d.relaunch({clearState: true}) if the app
keeps a login; without it, a second run goes on where the first one ended. A script given as a
file is a saved check, yours too: the first start that it makes itself does not open the app where
it was left. A script from stdin does.

Usage
  frostline run [flags] [ACTION] [NAME]

Examples
  # the last run of this device
  frostline run show --json
  frostline run list
  frostline run checks/look.ts
  frostline run - --timeout 600 --out-tokens 6000 < long-check.ts

Arguments
  ACTION             show | list | - (script from stdin) | FILE.js | FILE.ts
  NAME               show: last (default) or a run name

Flags
  --lang {js,ts}     script language (default: file extension or js)
  --timeout SECONDS  code mode: wall timeout in seconds (default 300, max 600)
  --out-tokens N     code mode: result cap in tokens (default 3000, range 256 to 20000)
  --wait SECONDS     queue behind a running script up to this many seconds
  --limit N          list: at most this many (default 20)
  --all              list: also the kit's own launches (warm-up and cache builds)

See also
  frostline run --help-all (every flag in full)
```

### `frostline review`

```text
What did this change do to the app?

Plays the same steps on the old and the new build, on phones of its own, and sorts what differs:
what you asked for, what is a surprise, what only moved, what got slower. It reads the elements
and the pictures of every screen, how the screens move frame by frame, crashes, errors, taps that
do nothing and pictures that flash by. A difference has to show twice, so what comes and goes by
itself is left out. It takes one to several minutes and goes on when your call ends: the same call
finds it again.

Usage
  frostline review BEFORE AFTER --flow FILE [--meant NAME] [flags]
  frostline review --check FOLDER [BEFORE AFTER]

Examples
  frostline review MyAppOld MyApp --flow buy.yaml --meant "Pay button"
  frostline review old/MyApp.app new/MyApp.app --flow buy.yaml --dark --json

Arguments
  BEFORE AFTER          the old and the new build: names from `frostline app list`, or paths of a
                        .app

Flags
  --flow FILE           the steps: a Maestro flow (.yaml), or a script with d in it (.ts, .js)
  -e, --env NAME=VALUE  a ${NAME} of the flow (repeatable). Not for a secret: the answer keeps the
                        steps
  --meant NAME          what you meant to change, as it is on the screen: a label or an id
                        (repeatable). Its change is not a surprise
  --dark                look once more in dark mode
  --large-text          look once more with large text
  --slow-network        look once more on a slow connection (3G), where what waits for the server
                        shows
  --no-motion           leave out the plays frame by frame, and the second ones when nothing
                        differs: quicker, and nothing about how the screens move
  --times N             play each side N times to time the taps (default: only when one seems
                        slower)
  --name TEXT           what to call it (default: the flow's name)
  --out DIR             put the answer into this new or empty folder
  --check FOLDER        is this answer true? Makes it again from its recordings, without a phone,
                        and compares the builds' files when you name them
  --wait SECONDS        stop waiting after this long (exit 5); the review goes on

The answer
  A short text, or with --json one line for an agent. The folder it names holds review.json with
  everything, the pictures of both sides, and every recording it was read from with its sum.
  before.files and after.files say which builds: cd My.app && find . -type f ! -name '._*' ! -name
  .DS_Store -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum

Exit codes
  0                     an answer, whatever it says
  1                     no answer, or one that does not hold (--check)
  2                     usage: nothing was played
  5                     --wait passed; the review goes on
```

### `frostline mcp`

```text
The MCP server for agents

Serves two tools over stdio: execute runs a JavaScript or TypeScript script against your device,
and search finds its operations and types (also the frostline://run/fl.d.ts resource). A server
started on a laptop login adds app, rn and net, which run on the laptop.

Usage
  frostline mcp [flags]
  frostline mcp install [--client claude|codex|cursor]... [--device NAME] [--folder DIR]...
  [--dry-run] [--diff]
  frostline mcp call TOOL [JSON-OBJECT]
  frostline mcp skill [--install [--dir DIR] | --refresh | --print]

Examples
  # on the box: every agent found here
  frostline mcp install
  # on a laptop
  frostline mcp install --client claude --device NAME
  frostline mcp call execute '{"device":"sim-2","script":"console.log(d.status())"}'
  # an agent on another machine
  claude mcp add frostline -- ssh USER@BOX frostline mcp

Commands
  install          add this server to your agents (Claude Code, Codex, Cursor)
  call             call one tool from a shell (arguments default to {}); prints its JSON result,
                   exit 1 on a tool error
  skill            install, refresh or print the agent skill

Flags
  --connect        on the box: print the command to run on your machine
  --device NAME    calls that name no device go here (same as FROSTLINE_DEVICE)
  --session ID     reconnect to this session before its grace ends
  --name NAME      name this session's device a-NAME
  --grace SECONDS  how long the session outlives its connection (5 to 3600, default 120)
  --keep           keep the session for 7 days after the connection ends
  --client NAME    install: only this agent (repeatable)
  --dry-run        install: print the changes and write nothing
  --diff           install: print each file's diff, not one line per file

Sessions
  One connection is one agent session with its own device (a-ID). Until the grace ends, its
  devices and the app data its runs made are its own. Then its devices go down and that app data
  is cleared; snapshots it saved stay. A person takes a session's device from a shell with
  frostline --device NAME up APP. The device you start without --device (solo) is yours: an agent
  reaches it only through a server started with --device solo, which shares your live session with
  that agent, and so does any serve token not pinned to devices.

Install
  install writes the frostline server into each agent's user config, on the box for its own agents
  or on a laptop for a box it logged in to (~/.claude.json or under CLAUDE_CONFIG_DIR,
  ~/.codex/config.toml or under CODEX_HOME, ~/.cursor/mcp.json) and the skill for Claude Code and
  Codex. It asks nothing and prints a line per file (--diff: diffs). It writes every file or none,
  keeps each file's owner and mode, and changes nothing on the box. A config it cannot parse, or
  one that is read-only, hard-linked or not a regular file, is left alone and the entry to add by
  hand is printed. Run it as yourself, not with sudo.

See also
  frostline mcp skill --print
  frostline help team
```

## Laptops and teams

### `frostline connect`

```text
Connect this machine to a box over ssh

Whoever can ssh to the box connects with one line; nothing to keep open, no port, no code. The
first time, on this machine: ssh you@BOX frostline connect you@BOX | sh. It installs the box's
client at ~/.local/bin/frostline and connects. Later boxes: frostline connect you@BOX. Calls then
reach the box through ssh, and ssh is opened again by itself when the network drops. A host of
~/.ssh/config works as typed (its port, jump host and key apply).

Usage
  frostline connect [-p PORT] [-J JUMP] [-i KEY] [--name NAME] [--default-device DEVICE]
  [USER@]HOST

Examples
  ssh you@box frostline connect you@box | sh
  frostline connect lab
  frostline context rm lab

Flags
  -p PORT                  the box's ssh port
  -J JUMP                  jump host(s), as ssh -J takes them
  -i KEY                   the ssh key file
  --name NAME              the context's name (default: the host)
  --default-device DEVICE  the device commands use when they name none

See also
  frostline context
  frostline login
```

### `frostline serve`

```text
Run this box's HTTPS service for your laptop

To reach this box from your laptop, run on the laptop: ssh you@BOX frostline connect you@BOX | sh.
connect switches this service on for your account; on a team box an admin lets people in with
frostline team add. The service runs in the background: frostline serve starts it by hand, in this
shell.

Usage
  frostline serve [--listen IP:PORT] [--i-understand-public]

Examples
  frostline serve

Flags
  --listen IP:PORT       the one address to listen on
  --i-understand-public  allow an address that is not private (not supported)

See also
  frostline connect
  frostline help team
  frostline token
```

### `frostline token`

```text
Tokens for a laptop, an agent or a job

A token lets one login drive this box as you, within its scopes and devices. It is printed once.
Run these in a shell on the box.

Usage
  frostline token create --name NAME --scope SCOPES [--device DEVICE]... [--ttl TIME]
  frostline token ls
  frostline token revoke NAME

Examples
  frostline token create --name ci --scope drive --device ci --ttl 7d
  # its open sessions end too
  frostline token revoke ci

Flags
  --name NAME      create: the token's name, for ls and revoke (required)
  --scope SCOPES   create: drive, install, forward or admin, separated by commas (required)
  --device DEVICE  create: only this device; repeat it for more (default: every device of yours)
  --ttl TIME       create: how long it lasts, such as 12h or 30d (default 30d, at most 365d)

Scopes
  drive            start, stop, read and control devices
  install          add apps
  forward          carry a port of the other machine to a device
  admin            the rest, builds included, which run code as you

See also
  frostline serve
  frostline help team
```

### `frostline team`

```text
Share one box with a team

Each member has their own devices, apps, data and login. Changes need sudo; a member with --admin
may read the lists.

Usage
  sudo frostline team add NAME [--host HOST]
  sudo frostline team invite NAME [--host HOST]
  sudo frostline team invite --revoke ID NAME
  sudo frostline team remove NAME [--force]
  sudo frostline team set NAME [--slots N] [--admin|--no-admin]
  sudo frostline team box --slots N [--admin NAME]
  frostline team ls [--devices]

Examples
  sudo frostline team box --slots 24 --admin ana
  sudo frostline team add ben
  sudo frostline team set ben --slots 4

Commands
  add          add a Linux account to the team and print its install line
  invite       a new install line for a member, or withdraw an unused one
  remove       take a member off the box; it ends everything that account runs there
  set          how many devices a member may run, and whether they may read the lists
  box          the box's total of devices; makes a personal box a team box
  ls           the members, or with --devices who runs what

Flags
  --host HOST  the name or address laptops use, when the box has no tailnet
  --slots N    devices at once, for one member (set) or the box (box)
  --force      remove: also stop the devices the member has running

See also
  frostline help team   (the steps for a new member)
  frostline serve
```

## More commands

### `frostline agent-device`

```text
Drive a device with an agent-device client

Serves the open agent-device daemon protocol (rpc protocol 3) on 127.0.0.1 for one device, so an
unmodified agent-device CLI, MCP server or skill drives it. Each request becomes an ordinary
Frostline call as you, on this machine or through --context, with the same token scope, device pin
and audit. An independent implementation, not affiliated with Callstack.

Usage
  frostline [--context NAME] agent-device --device NAME -- CMD [ARGS...]
  frostline [--context NAME] agent-device --device NAME [--config-out PATH]

Examples
  frostline agent-device --device d1 -- agent-device snapshot -i
  frostline --context team agent-device --device d1 -- claude

Forms
  -- CMD ARGS...               run CMD with AGENT_DEVICE_DAEMON_BASE_URL and
                               AGENT_DEVICE_DAEMON_AUTH_TOKEN set; the adapter exits with it
  (no CMD)                     standalone: write a --remote-config file under $XDG_RUNTIME_DIR
                               (mode 0600) and serve until Ctrl-C
  --config-out PATH            standalone: write the file here instead; its folder must be yours
                               with mode 0700

Commands served
  health, devices, capabilities, open APP|LINK [--relaunch], close, snapshot [-i], press/click
  TARGET [--double-tap|--hold-ms MS] [--settle], fill TARGET TEXT [--settle] (empty TEXT clears
  the field), type TEXT, scroll up|down|left|right [AMOUNT] [--pixels N], back [--settle],
  screenshot, find, get, is, wait, alert, the commands under Gestures and the device, and the
  lease calls. Every other command, and every other flag that asks for something, is refused and
  runs nothing; --settle-quiet and the --timeout of a press are taken, and the core's own settle
  decides the wait.

Targets
  A target is a ref of the last snapshot (@e3, or pinned: @e3~s12 or @e3-s12), x y, or a selector:
  terms that must all hold, with || between alternatives (role=button label="Log in" || id=login).
  Keys: id, role, text, label, value; visible, hidden, editable, selected, checked, focused,
  enabled, hittable. A selector that names more than one element taps nothing and lists them.

Reading and waiting
  find [BY] QUERY ACTION       BY: text, label, value, role, id; ACTION: click (default), list,
                               focus, fill, type, exists, wait, get text|attrs
  get text|attrs TARGET        one element's text, or all that is known of it, as it is now
  is CHECK SELECTOR            visible, hidden, exists, absent, editable, selected, checked,
                               focused, text VALUE; a no fails the command
  wait FORM [MS]               a time, text TEXT, a ref, a selector, absent SELECTOR, or stable;
                               10 s unless MS says so, at most 5 minutes
  alert [get|wait|accept|dismiss]
                               an alert of the app or of iOS (a permission prompt); --label names
                               the button when the labels do not say
  logs read [LINES] [CURSOR]   the app's log from its start, 100 lines unless LINES says so, at
                               most 500; the cursor of an answer goes on from there
  logs path | mark | clear | start | stop | doctor
                               path hands over a copy as a file, app-NAME.log; mark tells the
                               cursor of now; clear makes read and path begin now. The log is
                               always kept: start and stop change nothing
  network dump [CALLS] [WHAT]  the app's newest HTTP calls, 25 unless CALLS says so, at most 200;
                               WHAT: summary (default), headers, body, all. Passwords, tokens and
                               cookies are hidden. The record begins with the first dump: open APP
                               --relaunch then records from the app's first call
  record start | stop          a film of the screen with a dot at each touch, handed over at stop,
                               8 MiB at most; 15 frames a second unless --fps says so, and 1800
                               frames at most (2 minutes); --hide-touches leaves the dots out. One
                               at a time, and it ends with the adapter

Gestures and the device
  longpress TARGET [MS]        hold a target; 800 ms unless MS says so
  swipe X1 Y1 X2 Y2            --count N, --pause-ms MS, --pattern one-way|ping-pong
  focus X Y                    tap the field at a point
  home | appstate | shake      send the app to the background (open brings it back), name the app,
                               shake the device
  orientation SIDE             portrait, portrait-upside-down, landscape-left, landscape-right
  clipboard read | write TEXT  the device's clipboard
  keyboard [status|dismiss|enter|press KEY]
                               is it up, hide it, or press a key: a letter, a digit, or a name
                               such as tab
  settings NAME STATE          appearance light|dark; text-size SIZE; location on|off|set LAT LON;
                               faceid|touchid match|nonmatch|enroll|unenroll; permission
                               grant|deny|reset TARGET

Secure fields
  A password field is listed with password true and no value. Text filled into it, or typed after
  a tap on it, goes to the box as a secret on the call's input (type --secret): it is in no
  argument, reply or log line, and must be one line of keys a US keyboard has. Text goes as plain
  only into a field the session's own last snapshot shows is plain; after coordinates, a ref from
  another snapshot, open, scroll, back, a failed input, or a line break or tab in the text, the
  adapter reads the screen and sends what follows as a secret when any password field is on it. An
  app that moves focus by itself after a tap on a plain field is not seen.

Limits
  open takes an app installed on the box (frostline app list), a link (myapp://cart, https://…)
  for the app that runs, or both; never a path or a file: link. Screenshots, films and copies of
  the log stay in memory for one download. Only your own processes outside every device may
  connect; a client that puts the secret on its command line ends the adapter. In the standalone
  form another process can take the port once the adapter has stopped, and a SIGKILL leaves the
  file behind: prefer -- CMD.

See also
  frostline help mcp
```

### `frostline appium`

```text
Run WebDriverAgent for Appium's XCUITest driver

Runs WebDriverAgent, the XCUITest runner Appium's XCUITest driver talks to, on a device as a UI
test that never ends, bound to 127.0.0.1. Point an Appium server on the same machine at it with
appium:webDriverAgentUrl; the command prints the capabilities and holds the device until Ctrl-C or
--minutes. Bring WebDriverAgent yourself: Appium's WebDriverAgentRunner-Build-Sim-arm64.zip from
github.com/appium/WebDriverAgent releases, or your own simulator build. It is not part of
Frostline.

Usage
  frostline [--device NAME] appium --wda PATH --app PATH.app [--port N] [--minutes N]

Examples
  frostline appium --wda WebDriverAgentRunner-Build-Sim-arm64.zip --app MyApp.app
  # Appium Inspector at http://localhost:4723/inspector
  appium --use-plugins=inspector --allow-insecure='*:cors'

Options
  --wda PATH      the release zip, or a folder holding WebDriverAgentRunner-Runner.app (an Xcode
                  build's products folder)
  --app PATH.app  the app under test: the one app WebDriverAgent can launch in this run
  --port N        WebDriverAgent's port (default 8100); its MJPEG stream is on N+1000
  --minutes N     how long the device stays up (default 60, at most 1440)
  --device NAME   the device to run on (default appium)

Capabilities
  platformName iOS, appium:automationName XCUITest, appium:udid frostline, appium:platformVersion
  (printed), appium:webDriverAgentUrl, appium:skipLogCapture true, appium:noReset true. Give no
  app, bundleId or otherApps: the driver would install through a Mac's tools. Start the app with
  mobile: launchApp.

Limits
  One app per run: launch, terminate, activate and state work for the app under test, and another
  app's launch fails. Installing, removing or listing apps, the device clock, shake and
  permissions use a Mac's tools and fail. Any process on this machine, devices included, can reach
  the port while it runs. Refused on a team box, through --context and under sudo: run it on the
  box and forward the port with ssh -L.

See also
  frostline help test
```

### `frostline artifacts`

```text
Files your runs kept

Usage
  frostline artifacts COMMAND

Examples
  frostline artifacts list
  frostline artifacts read 00000000000000000000000000000000 --length 4096
  frostline artifacts save 00000000000000000000000000000000 ~/takes/lane1/take.mp4

Commands
  list  list kept files
  read  read a byte range
  save  copy a file to yours
```

#### `frostline artifacts list`

```text
List kept files

Usage
  frostline artifacts list [flags]

Flags
  --cursor CURSOR  where a previous page ended
  --limit N        at most N (default 25)
```

#### `frostline artifacts read`

```text
Read a byte range

Usage
  frostline artifacts read [flags] ID

Arguments
  ID              the artifact id (artifacts list)

Flags
  --offset BYTES  first byte (default 0)
  --length BYTES  how many
```

#### `frostline artifacts save`

```text
Copy a file to yours

Usage
  frostline artifacts save ID DEST

Arguments
  ID    the artifact id (artifacts list)
  DEST  a new file; missing folders are made as you
```

### `frostline compare`

```text
Compare two builds of your app

Runs one flow on two simulator builds and reports what changed, step by step: rows added, removed
or moved, and the parts of the picture that differ. The base runs twice and the head once; what
differs between the two base runs is noise and is left out. It runs as you; over a context the
builds go up and the pictures come back.

Usage
  frostline compare --base-app PATH.app --head-app PATH.app --flow FILE.yaml [flags]

Examples
  frostline compare --base-app build/Base.app --head-app build/Head.app --flow login.yaml

Flags
  --base-app PATH.app    the base simulator build
  --head-app PATH.app    the head simulator build
  --flow FILE.yaml       the Maestro flow to run on both
  --out DIR              where the pictures and the result go (default
                         frostline-compare-NAME-BASE-HEAD)
  --approve FILE         a JSON or YAML list of {step, region?, labels?} a reviewer accepted:
                         those changes pass
  --report-only          always exit 0; the report says what changed
  --pixels measured|off  measured compares pictures without the base runs' noise; off compares
                         rows only
  --head-ready TEXT      the label the head build shows when it is ready
  --deadline SECONDS     stop between passes after this many wall seconds (exit 5); --timeout is
                         the same

Exit codes
  0                      the same (or every change approved, or --report-only)
  41                     changed
  11                     the flow failed
  40                     infrastructure
  5                      --deadline passed
  2                      usage
  130                    interrupted with Ctrl-C (the passes done stay in --out)

Limits
  The builds are not copied: the passes run whatever is at --base-app and --head-app, so do not
  rebuild while it runs. A file only its owner can read (mode 0600) in a bundle or the flow's
  folder stays here.
```

### `frostline context`

```text
The boxes this machine uses

Usage
  frostline context ls | use NAME | rm NAME
  frostline --context NAME COMMAND

Examples
  frostline context use team
  frostline --context lab up MyApp

Commands
  ls        the boxes this machine has logged in to
  use NAME  send commands to this box from now on
  rm NAME   forget a box (log in again to use it)

See also
  frostline login
```

### `frostline fork`

```text
New device with this app data

Usage
  frostline fork [flags] [NAME]

Examples
  # a-f1: a's app, a's data, started again
  frostline --device a fork
  frostline --device a fork b --url myapp://cart

Arguments
  NAME                  its name (default PARENT-fN)

Flags
  --url URL             a deep link to open on the fork
  --ends {run,session}  what ends it (session)
  --wait S              prefs wait (default: flush)
```

### `frostline frame`

```text
Step frames, measure frame rate

Usage
  frostline frame [flags] ACTION [N]

Examples
  frostline frame freeze
  frostline frame step
  frostline frame step 30 --out /tmp/sheet
  frostline frame step 30 --scale native --out /tmp/film
  frostline frame resume

Arguments
  ACTION                  freeze, step [N], resume, status or stats (required)
  N                       with step: how many frames (1..600, default 1)

Flags
  --hz N                  with freeze (or a step that freezes): frames per app second (default 60)
  --out DIR               with step: copy each frame to DIR/NNNNNN.png
  --scale {native,1,2,3}  with step: the scale of each frame's picture: 1 (the presented 402x874
                          frame, default), 2, 3, or native (the app's own, 3x: 1206x2622). The
                          larger one is rendered from the same held moment
  --seconds N             with stats: the window, in wall seconds (default 5; 0.2 to 600)

See also
  frostline record
  frostline help motion
  frostline frame --help-all (every flag in full)
```

### `frostline help`

```text
Help for a command or topic

Usage
  frostline help [TOPIC]

Examples
  frostline help up
  frostline help --all
  frostline help --json
  frostline help time
  frostline help first-hour

Arguments
  TOPIC  a command (frostline help up), or time: durations on a --time-scale device
```

### `frostline live`

```text
Stream the screen and send touches, for a viewer

Usage
  frostline live

Examples
  frostline live < touches.jsonl > frames.bin
```

### `frostline login`

```text
Log in to a box

Saves the box as a context on this machine, so that frostline commands here run on its devices. An
admin makes the invite with frostline team invite NAME.

Usage
  frostline login INVITE|- [--address HOST:PORT] [--name NAME] [--default-device DEVICE]
  [--set-origin]
  frostline login URL --pin PIN [--core-key FP] [--name NAME] [--default-device DEVICE]
  [--token-file FILE]

Examples
  frostline login fl-invite-XXXX --name team
  frostline context ls

Flags
  -                        read the invite from stdin, so it is not in the process list (the
                           installer does this)
  --address HOST:PORT      where this machine reaches the box, when the invite's address does not
                           work here
  --name NAME              the context's name (default: from the box)
  --default-device DEVICE  the device commands use when they name none
  --set-origin             let this box update the frostline on this machine
  --pin PIN                with a URL: the box's pin, from its admin
  --core-key FP            with a URL: the box's key fingerprint to expect
  --token-file FILE        with a URL: read the token from this file

See also
  frostline context
  frostline help team
```

### `frostline net`

```text
The device's network

Usage
  frostline net COMMAND

Examples
  # the app thinks its server is broken
  frostline net fake --status 500
  frostline net calls
  frostline net probe 'https://api.example.test/health' --method HEAD
  frostline net status
  on the laptop: frostline net forward 8081

Commands
  calls    the HTTP calls the app made: address, status, time, size, and one in full
  fake     answer the app in its server's place: an error, an empty list, no internet, a slow
           answer
  clear    take the fakes back
  record   save captured HTTP responses to a deterministic cassette file for net replay
  replay   load a recorded cassette into the device to replay responses deterministically
  probe    request a URL from the app
  status   list the device's forwards
  forward  let the device reach here
```

#### `frostline net forward`

```text
Let the device reach here

Usage
  frostline net forward [flags] PORT

Examples
  frostline net forward 8081
  frostline net forward 8081 --to localhost:3000
  frostline net forward 8081 --end

Arguments
  PORT              the port the device reaches (NAME:PORT also names the host the app uses)

Flags
  --to localhost:P  the target on this machine's loopback (default: localhost:PORT)
  --end             end the forward of PORT
  --localhost       the running app reaches it at its own localhost:PORT too
```

#### `frostline net probe`

```text
Request a URL from the app

Usage
  frostline net probe [flags] URL

Arguments
  URL                  the http(s) URL to request

Flags
  --method {GET,HEAD}  GET or HEAD
  --contains CONTAINS  look for this UTF-8 text in the first 64 KiB of a GET response

origins the probe reaches:
  public hosts the app has already reached, with no setup.
  private, loopback, link-local and tailnet hosts (10/8, 172.16/12,
    192.168/16, 100.64.0.0/10, fd7a:115c:a1e0::/48): only if the box admin
    lists the exact origin, one per line, in /etc/frostline/probe-origins
    (root-owned, no group or world write): https://laptop.example.ts.net:8447
  never, even when listed: cloud metadata, 100.100.100.0/24, own tailnet IPs.
For a backend on the box, run frostline net forward PORT where the client is.
```

#### `frostline net status`

```text
List the device's forwards

Usage
  frostline net status
```

### `frostline rn`

```text
React Native Metro for a device, and JavaScript into a release build

up runs a React Native or Expo development build on a device against the Metro that runs on this
machine. Start Metro and your backends first, then run this where they run (your laptop, after
frostline login). In an Expo project, up without APP needs no build and no Metro of yours: it
fetches Expo Go from Expo, starts the project's Metro and opens the project, or names the native
packages that Expo Go does not have. up carries Metro and each --forward port to the device and
returns once the app is ready. push puts the project's JavaScript and images into a release build
a Mac made once (Release, arm64 simulator), with no Mac: it exports here, compiles Hermes
bytecode, and adds the app, or writes it to --out. It refuses when the project's native code
changed since that build.

Usage
  frostline rn up [APP] [--port PORT] [--forward PORT]... [--wait-for LABEL [--timeout SECONDS]]
  [--queue SECONDS]
  frostline rn up --attach | rn down | rn status
  frostline rn reload [--expect LABEL] [--settle SECONDS]
  frostline rn devmenu
  frostline rn tree [TEXT | X Y] [--all]
  frostline rn push APP [--shell PATH.app] [--project DIR] [--hermesc PATH] [--no-warm]
  frostline rn push --shell PATH.app --out PATH.app [--entry-file FILE] [--exporter NAME]
  frostline rn stamp PATH.app [--project DIR] [--native-input FILE]...

Examples
  frostline rn up MyApp --port 8081 --forward 3000 --wait-for Home
  frostline rn push MyRelease --shell MyApp.app
  frostline rn push --shell MyApp.app --out build/MyApp.app
  # in an Expo project
  frostline rn up

Commands
  up                   launch the app against Metro and leave it running; no APP in an Expo
                       project: Expo Go
  down                 stop it and its forwards
  status               what is running, and the last failed launch's run folder
  reload               reload the JavaScript bundle; over Expo Go's error page, open the project
                       again
  devmenu              open the app's React Native dev menu (Metro's d)
  tree                 which component of the project draws what the screen shows, and the line
                       that wrote it; with TEXT or a point, its props and state too
  push                 put the project's JavaScript into a release build and add it as APP; later
                       pushes reuse the build
  stamp                record the project's native inputs in a build made from it, so a push
                       refuses a native change

Flags
  --port PORT          Metro's port on this machine's 127.0.0.1 (default 8081)
  --forward PORT       a backend on 127.0.0.1 the app calls, at the device address rn up prints
                       (repeat up to 7 times)
  --wait-for LABEL     up: return once LABEL is on screen: it waits 60 s for it, in an agent's
                       shell only until the screen without it stands still, as with --timeout
  --timeout SECONDS    up: at most this long for that LABEL: over sooner when the screen without
                       it stands still for 10 s, or for 2 s with a label like it
  --queue SECONDS      up: another phone has the machine or this device: wait in line until it
                       ends, and start then (at most 1800)
  --attach             up: hold the session in this process (default: return once ready)
  --expect LABEL       reload: wait for LABEL after reloading, up to 120 s, and in an agent's
                       shell as --wait-for does
  --settle SECONDS     reload: how long after the reload before it (default 20; a second one right
                       after the first can end the app)
  --all                tree: every component that the project wrote, those without a word of their
                       own too
  --shell PATH.app     push: the release build to start from (default: the one the last push of
                       APP used)
  --out PATH.app       push: write the app there and add nothing; needs no device
  --project DIR        push, stamp: the project (default this folder); its dependencies must be
                       installed
  --entry-file FILE    push: the entry the build used (default the exporter's own)
  --exporter NAME      push: expo or react-native (default expo when the project has it)
  --hermesc PATH       push: the Hermes compiler (default the project's; on arm64 Linux it runs
                       under qemu-x86_64)
  --native-input FILE  push, stamp: one more file the native build reads; kept with the build
  --no-warm            push: add the app without its first launch

See also
  frostline net status
  frostline help team
```

### `frostline scene`

```text
Stream the scene, for a drawn viewer

Usage
  frostline scene [flags]

Examples
  frostline --device NAME scene > scene.records

Flags
  --form {1,2}  2: also the messages that only form 2 of the stream has, each before the images it
                names
```

### `frostline simctl`

```text
Apple's simctl for build scripts and CI lines

Answers eight words of xcrun simctl with Apple's texts and exit codes, so that a line written for
a Mac goes on working. Every phone type is a simulator with each iOS that is set up here, under a
UDID that stays the same on every machine. The build tools' xcrun simctl comes here too.

Usage
  frostline simctl WORD ...

Examples
  frostline simctl list devices available -j
  frostline simctl bootstatus 'iPhone 17' -b
  frostline simctl io booted screenshot screen.png

Words
  list [-j] [SECTION] [TERM]  device types, runtimes, devices and pairs, as text or JSON
  boot DEVICE                 start a phone; it is up when the command ends
  bootstatus DEVICE [-b]      wait until it is up; -b starts it
  install DEVICE PATH.app     add an app, for all phones of your account (frostline app add)
  launch DEVICE BUNDLE        end what is open on the phone and start an added app; prints BUNDLE:
                              PID
  io DEVICE screenshot FILE   write the screen as a PNG; - is the output
  runtime match list -j       the iOS that runs what each SDK builds, as fastlane asks
  shutdown DEVICE|all         end a phone; all ends those that simctl started, and no other phone
                              of yours

DEVICE
  A UDID, a name, or booted. With a name that several iOS have, the phone that is up is taken,
  else the one of the default iOS. A name and booted mean phones that simctl started; one that
  frostline up started is in the list too, and only its UDID names it.

Other words
  Any other word of Apple's is refused by its name with exit 69, and nothing is done; the message
  names the command of Frostline that does the same, where there is one.

See also
  frostline help up
```

### `frostline update`

```text
Change or roll back the kit

Move to the newest release, or to a kit you name, and roll back.

Usage
  frostline update [flags]

Flags
  --from SRC              a kit you name instead of the newest release: a path or an https URL
  --sha256 SHA256         the tarball sha256 (REQUIRED for a URL; checks a path too when given)
  --yes                   move to the newest release without the question (needed off a terminal;
                          a person decides this)
  --rollback              move back to the previous kit
  --list                  the kits on this box and which is active
  --no-derive             switch without re-deriving (for a byte-identical kit)
  --force-derive          re-derive even if the recipe did not change
  --xctest-platform PATH  with --derive: Xcode 26.6 iPhoneSimulator.platform/Developer copy
  --warm                  wait for the background warm-up after the switch
  --no-warm               installed box: skip setup's prewarm launch after the switch. The first
                          start of an app then builds the view and, when the new kit needs it,
                          reads all of iOS once, about 30 s, and again at each start until an app
                          without saved data was started
  --no-gc                 keep every cached resource view
  -v, --verbose           show the tarball sha256
  --json                  one JSON object on stdout (the default when stdout is not a terminal)
  -q, --quiet             print only the result and errors

See also
  frostline update --help-all (every flag in full)
```

### `frostline version`

```text
This kit's release and sources

Usage
  frostline version [flags]

Examples
  frostline version --json
  frostline version --licence

Flags
  --licence  the source offer for the kit's GPL-licensed parts and where its licences are
```

## Kit extensions

Commands the kit adds as extensions. Each prints its own page: `frostline NAME --help`.

- `frostline limits`: the limits that apply to you now, and how to raise them
- `frostline matrix`: visual checks of an app across isolated devices
- `frostline usage`: what your runs used of the box: device time, CPU, memory, calls
