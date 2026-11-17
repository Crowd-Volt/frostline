# Frostline alpha quick start (for agents)

Frostline runs iOS simulator apps on Linux. This page is written for an AI agent driving Frostline on behalf of its
user: exact commands, in order, with the flags the CLI actually accepts (every `frostline` command on this page is parsed
by the CLI's own argument parser before each release: `canon/stack/kit/alpha_doc_check.py`). Every command prints one JSON
object when piped or with `--json`; on a terminal it prints short text.

Everything below assumes the machine is set up. If not, run the installer you downloaded next to the kit first:
`sudo bash ./install-canon4.37.4.sh --yes` (the name carries the release; one line per step; the full log is
`/var/log/frostline-install.log`). Use `bash`: a downloaded installer is not executable, so `sudo ./install-...sh` answers
"command not found". Use `--yes`: without it the installer stops and asks one question, and an agent has no terminal to
answer on. `frostline --version` names the release you are on (for example `canon 4.37.4`) and the kit's content hash.

What needs more than the installer:

- **Tests** need your Xcode's XCTest files (Xcode 26.6 or later), copied once from a Mac. There is no Mac-free route for
  tests in this alpha; see "Run the app's tests" below.
- **Video:** `frostline record --video` encodes with ffmpeg. The installer adds it in the background; if it could not,
  `sudo apt install ffmpeg`. Without it you still get every frame, and `record` says why there is no video.
- **Apps that compile Metal shaders at run time** (React Native Skia, MapLibre maps) need LLVM 19's compiler:
  `sudo apt install clang-19 llvm-19 llvm-19-dev` (Ubuntu 24.04's packages; the labs run `19.1.1-1ubuntu1~24.04.2`, and
  any 19.1.x works: the shader plugin is built on your machine against your own `llvm-config-19`). `frostline selftest`
  shows whether this works (`msl_source_compilation`).

## Confirm it is ready

```sh
frostline setup --status --json          # the iOS runtime, one JSON object
frostline status                         # is an app running right now?
frostline apps                           # what can you `up` by name
```

## Launch an app

```sh
frostline add MyApp.app                  # install a simulator build (once per build)
frostline add build.tar.gz --name MyApp  # a .zip or .tar.gz straight from the Mac also works
frostline up MyApp                       # wait for the first screen (on a terminal, also saves it next to you)
frostline up --app ./MyApp.app           # or launch an .app you have not added yet
frostline status                         # running / ended; shows the session id and run dir
```

`frostline up` returns the run directory in its JSON (`"run": "…"`). That directory is where `report` reads from.

A session lasts 23 minutes by default, then the app is stopped: `frostline status` shows `remaining_s`. For longer work,
`frostline up MyApp --minutes 60` (10, 23 or 60). `--variant TOKENS` changes how an app is launched; ALPHA-KNOWN-ISSUES.md
names the ones worth trying (for example `frostline up MyApp --variant noindiummetal`).

## See and touch the screen

```sh
frostline screenshot                     # a PNG under the run dir (or: frostline screenshot /tmp/s.png)
sudo -u frostline /opt/frostline/bin/frostline screenshot --native /var/tmp/s3.png   # at the app's scale (1206 x 2622 px with up --scale 3); service account only from 4.37.2 to 4.37.4
frostline ui-tree                        # what is on screen: labels, text, positions
frostline ui-tree --json                 # the same as JSON (nodes have x/y/width/height)
frostline tap 200 400                    # tap a point (points = pixels at 1x; 402x874)
frostline tap-label "Sign in"            # tap by label; --contains "Sign" --wait 5 for a loose match
frostline tap --text "Continue"          # tap text the tree has no label for (reads the screen)
frostline type "hello"                   # type into the focused field
frostline type --secret < password.txt   # a password: read from stdin, never echoed or logged
frostline swipe 200 700 200 200 300     # swipe (scroll down); the last number is ms
frostline key return                     # a keyboard key (key return|backspace|escape|tab|space, --count N)
frostline back                          # tap the visible back control; ok only if the app navigated (else not-navigated, exit 15)
frostline wait-stable 500                # wait until the screen is unchanged for 500 ms
```

Use `ui-tree` (or the accessibility tree it wraps) before tapping: labels and frames are the ground truth, not a
screenshot pixel location.

## Record it (with sound), and slow time down

```sh
frostline record /tmp/take --seconds 10            # every presented frame + its present time
frostline record ~/take --seconds 5 --video       # also video.mkv (H.264 VFR, needs ffmpeg) with device audio if playing
frostline audio                                    # the device's sound capture: level stats (16-bit WAV on the device clock)
frostline audio --window 0.5 --per-window          # RMS and peak for every half second
frostline audio --out sound.wav                    # copy the WAV next to you
frostline record /tmp/game --seconds 5 --region 0,120,402,600 --video   # count changed pixels in a viewport
frostline up MyApp --time-scale 4                  # device clocks at 1/4: a slow renderer completes every frame
frostline up MyApp --scale 3                       # the app sees an iPhone's 3x screen (default 1 in this release)
frostline up MyApp --language fr-FR --locale fr_FR # device language and region (a new device is en-US)
```

`--time-scale N` (2..1000) slows only the device clocks; `up` still returns in host wall-clock time.

`record`, `report` and `audio --out` write into any directory you can write (your home included), and the files are
yours. `frostline audio` says "no audio capture in this session" when the app played nothing.

## Run the app's tests

**This needs a Mac once:** copy Xcode.app (26.6 or later, e.g. 27.2) from a Mac to this machine, somewhere the
`frostline` service user can read (for example `/var/tmp/Xcode.app`). Apple's XCTest files are never in the kit, and this
alpha has no route without them. `frostline test --list` works without them.

```sh
# once per machine: point setup at that Xcode (Xcode.app, or its iPhoneSimulator.platform, or that platform's Developer folder)
frostline setup --derive --xctest-platform /var/tmp/Xcode.app
frostline test path/to/test-products --list              # the tests it would run (no Xcode files needed)
frostline test path/to/test-products --junit out.xml
```

`frostline test` runs a `.xctestrun` (logic and UI test bundles) with JUnit output; `--max-iterations N` relaunches
after a crash or hang (each skips started tests, xcodebuild-style).

## When something goes wrong

```sh
frostline doctor                          # explain the last launch, or check this machine
frostline logs --native --tail 40         # the app's stderr
frostline logs --grep Error                # filter it
frostline report                          # one scrubbed, audited .tar.gz bug bundle, in this directory, as your file
frostline report --run DIR --out /tmp     # for a specific run directory, written to /tmp
```

`report` prints the bundle path and a short summary, and never uploads anything; the user sends the `.tar.gz` themselves.
It scrubs secrets (tokens, passwords, cookies, Authorization headers, API keys, JWTs, private keys, emails, public IPs,
secure-field text) and refuses to write the bundle if a secret survives.

## Stop and reset

```sh
frostline down                            # PID-scoped teardown of this session
frostline up MyApp --clear-state          # next launch: a fresh app (forgets its saved data)
frostline data clear MyApp                # or erase one app's saved data (frostline data list shows what is kept)
```

## A box for several people

**Team members are trusted.** Team mode keeps members from tripping over each other (own devices, own apps, refusals on
others' devices), but any member's app or tool code can read shared state and can take over other members' devices. Only
add people you'd give admin access to the box.

Install with `sudo bash ./install-canon4.NN.sh --yes --team`, then add each person: `sudo usermod -aG frostline-users NAME`
(admins also `-aG frostline-admin`). Everyone ssh-es in as themselves and runs `frostline` as usual:

```sh
frostline up MyApp                        # on your own device (named after you); the others are not blocked
frostline devices                         # every device with its owner
frostline add MyApp.app                   # filed as you/MyApp; --shared puts it there for everyone
frostline up bob/MyApp                    # someone else's app, on your device
frostline remove MyApp                    # remove an app you added
frostline --device bob down --force       # admins only: act on someone else's device
frostline up MyApp --solo                 # admins only: the whole-box session (refused while others' devices are up)
frostline view                            # your own viewer on your own port; it prints the URL
claude mcp add frostline -- ssh you@BOX frostline mcp   # an agent's MCP acts as you too
```

Another person's device can be looked at (status, screenshot, ui-tree) but not changed (exit 2, `permission`, with the
owner's name). Files you ask for (screenshots, recordings, reports, flow output) are written as your own files. A plain
`frostline up` goes to your own device, admins included; the whole-box session needs `--solo`. Root or the service user
itself keeps the old single-session behaviour. From your own account `frostline exec --up` starts its app on your own
device; as root or the service user it starts a tool device (a free slot that ends when idle), so it no longer blocks
other launches. Setup and update are for admins.

## Move to a fixed kit

```sh
frostline update --from ./frostline-kit.tar --sha256 HEX   # from your admin account, WITHOUT sudo; apps and data are kept
frostline update --rollback                                # back to the kit you came from
frostline --version                                        # the release (canon 4.37.4) and kit hash, and where its source is
```

The first app after an update builds the new kit's runtime view (about 30 s). See ALPHA-UPDATE.md.

## A clean state on every launch path

`--clear-state` is a one-shot launch with a guaranteed empty state (the app launches as if newly installed, with no saved
account). It works on every path an agent launches through:

```sh
frostline up MyApp --clear-state          # boot + launch: a fresh app
frostline relaunch --clear-state          # restart an installed app on the running device: a fresh app
frostline test tests-out --clear-state    # erase the UI-test target app's data before the tests
```

`--clear-state` resets the app's data container, its app-group containers, `Library/Preferences` (the `group.*` suites
included), cookies and HTTP storage, caches, `tmp` and its keychain items: the app starts with nothing it saved. To keep the
keychain, as a Mac simulator reinstall does, pass `--keep-keychain`:

```sh
frostline data clear MyApp --keep-keychain    # erase everything except the app's keychain items
frostline up MyApp --clear-state --keep-keychain
```

A group container that another installed app on the same device also uses is kept (with a warning); delete it anyway with
`--force`.

## For the agent itself

```sh
frostline mcp --connect                   # prints the one command to run on your agent's machine (MCP over ssh)
```

Output is JSON when piped or with `--json`; every error names the next command to run. One app runs per device at a
time (`frostline devices` lists concurrent devices and their CPU budgets; `--device NAME` or `FROSTLINE_DEVICE=NAME`
drives a specific one).
