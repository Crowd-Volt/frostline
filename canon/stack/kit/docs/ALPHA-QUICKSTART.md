# Frostline alpha quick start (for agents)

Frostline runs iOS simulator apps on Linux. This page is written for an AI agent driving Frostline on behalf of its
user: exact commands, in order, with the flags the CLI actually accepts (MEASURED against `frostline <cmd> --help` on a
canon4.32 kit). Every command prints one JSON object when piped or with `--json`; on a terminal it prints short text.

Everything below assumes you have a kit unpacked and a machine set up. If not, run `sudo ./install.sh` first (one line
per step; the full log is `/var/log/frostline-install.log`).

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
frostline up MyApp                       # wait for the first screen; saves a screenshot next to you
frostline up --app ./MyApp.app           # or launch an .app you have not added yet
frostline status                         # running / ended; shows the session id and run dir
```

`frostline up` returns the run directory in its JSON (`"run": "…"`). That directory is where `report` reads from.

## See and touch the screen

```sh
frostline screenshot                     # a PNG under the run dir (or: frostline screenshot /tmp/s.png)
frostline ui-tree                        # what is on screen: labels, text, positions
frostline ui-tree --json                 # the same as JSON (nodes have x/y/width/height)
frostline tap 200 400                    # tap a point (points = pixels at 1x; 402x874)
frostline tap-label "Sign in"            # tap by label; --contains "Sign" --wait 5 for a loose match
frostline tap --text "Continue"          # tap text the tree has no label for (reads the screen)
frostline type "hello"                   # type into the focused field
frostline type --secret < password.txt   # a password: read from stdin, never echoed or logged
frostline swipe 200 700 200 200 300     # swipe (scroll down); the last number is ms
frostline key return                     # a keyboard key (key return|backspace|escape|tab|space, --count N)
frostline back                          # tap the visible back control
frostline wait-stable 500                # wait until the screen is unchanged for 500 ms
```

Use `ui-tree` (or the accessibility tree it wraps) before tapping: labels and frames are the ground truth, not a
screenshot pixel location.

## Record it (with sound), and slow time down

```sh
frostline record /tmp/take --seconds 10            # every presented frame + its present time
frostline record /tmp/take --seconds 5 --video     # also video.mkv (H.264 VFR) with device audio if playing
frostline audio --stats                            # the device's sound capture (16-bit WAV on the device clock)
frostline audio --mux /tmp/take --out take.mp4     # mux the audio with a frame capture
frostline record /tmp/game --seconds 5 --region 0,120,402,600 --video   # count changed pixels in a viewport
frostline up MyApp --time-scale 4                  # device clocks at 1/4: a slow renderer completes every frame
```

`--time-scale N` (2..1000) slows only the device clocks; `up` still returns in host wall-clock time.

## Run the app's tests

```sh
# once per machine: point setup at the Xcode you copied from a Mac, then run a test bundle
frostline setup --derive --xctest-platform /path/to/Xcode.app
frostline test path/to/test-products --junit out.xml
```

`frostline test` runs a `.xctestrun` (logic and UI test bundles) with JUnit output; `--max-iterations N` relaunches
after a crash or hang (each skips started tests, xcodebuild-style).

## When something goes wrong

```sh
frostline doctor                          # explain the last launch, or check this machine
frostline logs --native --tail 40         # the app's stderr
frostline logs --grep Error                # filter it
frostline report                          # one scrubbed, audited .tar.gz bug bundle for the last session
frostline report --run DIR --out /tmp     # for a specific run directory, written to /tmp
```

`report` prints the bundle path and a short summary, and never uploads anything; the user sends the `.tar.gz` themselves.
It scrubs secrets (tokens, passwords, cookies, Authorization headers, API keys, JWTs, private keys, emails, public IPs,
secure-field text) and refuses to write the bundle if a secret survives.

## Stop and reset

```sh
frostline down                            # PID-scoped teardown of this session
frostline up MyApp --clear-state          # next launch: a fresh app (forgets its saved data)
frostline data --erase MyApp              # or erase one app's saved data
```

## Move to a fixed kit

```sh
frostline update --from ./frostline-kit.tar --sha256 HEX   # from your admin account; your apps and data are kept
frostline update --rollback                                # back to the kit you came from
frostline --version                                        # which kit is active, and where its source is
```

The first app after an update builds the new kit's runtime view (about 30 s). See ALPHA-UPDATE.md.

## For the agent itself

```sh
frostline mcp --connect                   # the one line to wire an agent to this box (MCP on stdio)
```

Output is JSON when piped or with `--json`; every error names the next command to run. One app runs per device at a
time (`frostline devices` lists concurrent devices and their CPU budgets; `--device NAME` or `FROSTLINE_DEVICE=NAME`
drives a specific one).
