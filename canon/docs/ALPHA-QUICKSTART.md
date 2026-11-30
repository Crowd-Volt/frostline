# Frostline alpha quick start (for agents)

Frostline runs iOS simulator apps on Linux. This page is written for an AI agent driving Frostline on behalf of its
user: exact commands, in order, with the flags the CLI actually accepts (every `frostline` command on this page is parsed
by the CLI's own argument parser before each release). Every command prints one JSON object when piped or with `--json`;
on a terminal it prints short text. `frostline help --json` is the whole CLI (verbs, options, examples, exit codes) as one
object, and `frostline help VERB` is one verb with examples.

## The first hour

```sh
frostline doctor --host                  # 1 install check: this machine, the runtime, the host tools; fix what it names
frostline add MyApp.app                  # 2 add: once per build (.app, .zip or .tar.gz)
frostline up MyApp --minutes 60          # 3 up: returns at the first screen
frostline look                           # 4 drive: the screen in one call (picture, labels, did it change)
frostline tap-label "Sign in" --wait 5 --expect-visible "Welcome" --step sign-in
frostline wait-for "Loading" --gone --timeout 20        # 5 check: wait on a condition, never on a clock
frostline expect --visible "Welcome" --step signed-in   #   exit 16 with a screenshot and the tree if it did not happen
frostline stats --seconds 5              #   one measured window: frame rate, memory, CPU
frostline record /tmp/take --seconds 5 --video --min-frames 1   # 6 record: frames, times and video.mkv (also of a still screen)
frostline down --all --wait              # 7 clean up: every device of yours, and proof that nothing is left
frostline run show                       #   afterwards: what the run was and how it ended
```

Three rules that replace most helper scripts:

- **Wait on a condition, never sleep.** `frostline wait-for LABEL` (or `--gone`), `frostline find LABEL --wait 10`,
  `frostline tap-label LABEL --wait 5`, `frostline wait-stable` (the screen is still). For everything that is not a label:
  `frostline wait --for ready`, `--for device-gone`, `--for cache-ready`, `--for background-idle`, `--for quiet --hold 180` (no background job and no device up, in a row), `--for run-done NAME`,
  `--for file PATH` (4.37.6). No loop around `ui-tree`, `status` or `pgrep`.
- **Check, do not guess from a screenshot.** Put `--expect-visible`, `--expect-gone`, `--expect-change` or
  `--expect-navigated` on the action, or run `frostline expect` after it. A step that did not happen stops there (exit 16)
  and says what is on screen instead. An input without a check returns after delivery; the next call on the device waits
  for the screen to settle and carries the effect as `previous_input` (`--settle` waits in the call).
- **Ask the CLI, do not scrape files.** `frostline status` (state, time left, the background job and when it is due),
  `frostline ps` (what is up and what is left over), `frostline run show` (what a run was and how it ended),
  `frostline logs --run last` (a finished run's logs), `frostline doctor` (why a launch failed), `frostline gc --dry-run`
  (disk). Every error carries `next`: the command to run next.

New in 4.37.6 on this page: `wait --for`, `look`, `stats` (its frame rate needed `up --framestats`; every launch has frame statistics now), `ps`, `down --all --wait`, `run show` /
`run list`, `logs --run` / `--service` / `--launcher`, `gc`, `ui-tree --text`.
New in 4.37.5 on this page: `expect` and the `--expect-*` options, time units (`frostline help time`), `help VERB` /
`help --all` / `help --json`, `--timeout` on every verb, `up --minutes N` for any N from 1 to 1440, `record --native`.

A first install needs an arm64 Linux machine with 2 CPUs, 8 GiB of memory and 45 GB of free disk (the installer checks
all three and warns under 12 GiB; 4 CPUs and 16 GiB is the size we test most).
The kernel must have the `PROCMAP_QUERY` call (Linux 6.11 or newer): Ubuntu 24.04 with the HWE kernel, or your cloud's
rolling kernel. The installer checks it and names the package when it is missing.

Everything below assumes the machine is set up. If not, run the installer you downloaded next to the kit first:
`sudo bash ./install-canon4.37.9.1.sh --yes` (the name carries the release; one line per step; the full log is
`/var/log/frostline-install.log`). Use `bash`: a downloaded installer is not executable, so `sudo ./install-...sh` answers
"command not found". Use `--yes`: without it the installer stops and asks one question, and an agent has no terminal to
answer on. `frostline --version` names the release you are on (for example `canon 4.37.9.1`) and the kit's content hash.

What needs more than the installer:

- **Tests** need your Xcode's XCTest files (Xcode 26.6 or later), copied once from a Mac. There is no Mac-free route for
  tests in this alpha; see "Run the app's tests" below.
- **Video:** `frostline record --video` encodes with ffmpeg. The installer adds it in the background; if it could not,
  `sudo apt install ffmpeg`. Without it you still get every frame, and `record` says why there is no video.
- **Apps that compile Metal shaders at run time** (React Native Skia, MapLibre maps) need LLVM 19's compiler:
  `sudo apt install clang-19 llvm-19 llvm-19-dev` (Ubuntu 24.04's packages; tested with `19.1.1-1ubuntu1~24.04.2`;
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
`frostline up MyApp --minutes 60` (any whole number from 1 to 1440; the default is 23). `--variant TOKENS` changes how an app is launched; ALPHA-KNOWN-ISSUES.md
names the ones worth trying (for example `frostline up MyApp --variant noindiummetal`).

## See and touch the screen

```sh
frostline screenshot                     # a PNG under the run dir (or: frostline screenshot /tmp/s.png)
frostline screenshot /tmp/s3.png --native   # at the app's scale (1206 x 2622 px at the default 3x)
frostline look                           # the screen in one call: a PNG, the labels top to bottom, whether it changed
frostline ui-tree                        # what is on screen: labels, text, positions
frostline ui-tree --json                 # the same as JSON (nodes have x/y/width/height)
frostline tap 200 400                    # tap a point (points = pixels at 1x; 402x874)
frostline tap-label "Sign in"            # tap by label; --contains "Sign" --wait 5 for a loose match
frostline tap --text "Continue"          # tap text the tree has no label for (reads the screen)
frostline tap-label "Sign in" --expect-visible "Welcome"   # fail (exit 16, screenshot + tree) unless that label shows up
frostline expect --visible "Welcome" --timeout 10        # the same check after any other command
frostline type "hello"                   # type into the focused field
frostline type --secret < password.txt   # a password: read from stdin, never echoed or logged
frostline swipe 200 700 200 200 300     # swipe (scroll down); the last number is ms
frostline key return                     # a keyboard key (key return|backspace|escape|tab|space, --count N)
frostline back                          # tap the visible back control; ok only if the app navigated (else not-navigated, exit 15)
frostline wait-for "Done" --timeout 30   # wait until a label is on screen (--gone: until it has left); app seconds
frostline find "Sign in" --contains --wait 10   # the same, returning the element without tapping it
frostline wait-stable 500                # wait until the screen is unchanged for 500 ms
```

Durations are app time: on a device started with `--time-scale N` they last N times longer on the wall, and every result
echoes both. `800`, `800ms`, `1.5s`, `app:4s` and `wall:64s` are all accepted; `frostline help time` has the full rules.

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
frostline record /tmp/take3x --native --seconds 5 --video   # every presented frame at the app's own scale (3x by default)
frostline up MyApp --time-scale 4                  # device clocks at 1/4: a slow renderer completes every frame
frostline up MyApp --scale 1                       # opt out of the iPhone's 3x screen (default 3 = 1206 x 2622 px; Flutter apps and games get 1 by rule, not SwiftUI or Compose apps)
frostline up MyApp --language fr-FR --locale fr_FR # device language and region (a new device is en-US)
frostline up MyApp --timezone America/New_York   # device time zone (default: your TZ, else this machine's zone)
```

`--time-scale N` (2..1000) slows only the device clocks; `up` still returns in host wall-clock time. `--minutes` is host minutes too, so `--minutes 240 --time-scale 6` is 40 app minutes (`up` prints both lengths; `status` shows `remaining_s` in host time and `remaining_app_s`).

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
frostline doctor --host                   # check this machine (disk floor and host tools included)
frostline status                          # is the session still there, and how long it has left
frostline run show                        # the last run as one object: how it started and ended, which logs it kept
frostline logs --run last --native --tail 40   # the logs of a run that has ended (frostline run list names older ones)
frostline ps                              # every device that is up, and any process left over
frostline bench --quick                   # is this box as fast as it should be? launch, start-up, ui-tree, screenshot against the budgets
frostline gc --dry-run                    # disk: what can be removed; frostline gc --yes removes exactly that list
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
frostline down --all --wait               # every device of yours, then a check that no process is left
frostline wait --for device-gone          # after a down: returns when nothing of the device is left
frostline up MyApp --clear-state          # next launch: a fresh app (forgets its saved data)
frostline data clear MyApp                # or erase one app's saved data (frostline data list shows what is kept)
```

## A box for several people

**Team members are trusted.** Team mode keeps members from tripping over each other (own devices, own apps, refusals on
others' devices), but any member's app or tool code can read shared state and can take over other members' devices. Only
add people you'd give admin access to the box.

Install with `sudo bash ./install-canon4.NN.sh --yes --team`. Each person needs a Unix account on the box. Add them with
`sudo frostline team add NAME`: it puts NAME in the team, switches on their own serve (a port of their own, started for
them) and prints a one-time invite that starts with `flinv3:` (valid 24 hours, shown once), plus the one install line to run
on their laptop. `sudo frostline team invite NAME` does the same for an existing member (a fresh invite; it also switches their
serve on if it was off), `team invite --revoke ID` withdraws an invite, `team ls` lists members, and
`sudo frostline team remove NAME` stops their serve and takes them out of the team. Admins also get
`sudo usermod -aG frostline-admin NAME`. A serve is switched on only by `team add` and `team invite`; an install or upgrade
restarts the serves that are on and never turns one on or off. To switch one off and keep the person in the team:
`sudo systemctl disable --now frostline-serve@NAME` (`team add NAME` or `team invite NAME` switches it on again).

**Your own laptop on a box you installed alone.** A box installed without `--team` has no team and no serves, so a laptop's
own `frostline` is not available yet. Run the installer again with `--team` (your apps and devices are kept), then
`sudo frostline team add YOU` with your own account name: it prints the install line for your laptop. Until then the ssh
routes below work on any box.

On NAME's laptop no ssh is needed. Run the install line that `team add` prints (it starts `printf ... | curl ... | sh -s --
'flinv3:...'`) as your own user, not root. The laptop can be macOS or Linux, x86_64 or arm64: the line picks the front for
it. It downloads the front from the box, checks it against the box's pinned key, starts it once and logs in with the invite,
so there is no separate login step. The invite is used up only by that last step: if anything before it fails, fix it and
run the same line again. The invite's token covers driving devices, installing apps and forwarding.

**Did you install an older frostline client?** The first alpha's laptop client was a Python file that ran `frostline` over ssh
(you saved a box with `context add NAME ssh://...`). It is gone, and the install line above replaces it: it overwrites
`~/.local/bin/frostline`, says so, and logs in again (the boxes the old client saved are not read). A box built from this
change answers the old client's `look` with `this frostline client is older than the box` and the command that makes the install
line (`sudo frostline team invite NAME`, run by an admin on the box), where earlier boxes said `unrecognized arguments`.

```sh
frostline up MyApp                                    # runs on the box; local .app files are uploaded
frostline context ls                                  # the boxes this laptop has logged in to
frostline version                                     # this laptop's front, then the box's build
frostline ps                                          # your own devices on the box
frostline help                                        # the verbs that run from a laptop
```

**MCP from the laptop.** The invite's token is enough. On the laptop, `frostline mcp install --device NAME` adds Frostline's MCP server to
each agent it finds there: Claude Code (`~/.claude.json`, which also gets the agent skill), Codex (`~/.codex/config.toml`) and Cursor
(`~/.cursor/mcp.json`). `--client claude|codex|cursor` names the ones you want, and `--dry-run` prints the change and writes nothing. It
asks nothing, prints what it changes, writes only the laptop's files, and changes nothing when run again. Run it as yourself, not with sudo. It writes every
file or none, and refuses a config that is read-only, hard-linked or that it cannot parse (`frostline mcp --help`). The entry starts the laptop's
`frostline` with your current context (or `--context NAME`). Restart the agent afterwards; the server's `execute` and `search` act on your
own devices. Code Mode (`run`) is on by default, so `execute` works with the invite's token; an admin can turn it off with `--no-code-mode` at install or `echo off | sudo tee /etc/frostline/run`. To give an agent one device only, make a pinned token on the box
as NAME (`frostline token create --name N --scope drive --device D`; it prints the token once, so save it in a file on the laptop) and log in with
it under its own name: take URL and PIN from the invite login (`frostline context ls --json`: the `url` and `pin` fields) and FP from the invite
(the 64 hex digits after the pin: `flinv3:HOST:PORT:PIN:FP:...`). Always give the login a `--name`: without one it is named after the box, the
same name as the invite login, and it replaces that login.

```sh
frostline login URL --pin PIN --core-key FP --name BOX-agent --token-file FILE
frostline context ls                                  # both logins; the invite's stays current
```

### Reaching the box: local / tailnet / your VPN or private network / ssh tunnel

A laptop talks HTTPS to its own serve, on that member's port (7401 and up; `sudo frostline team ls` lists them). The invite
carries the key the serve must present, so the route you take changes where the laptop connects and nothing about whom it
trusts: a server with any other key is refused before the invite's code or a token is sent. That also means a proxy that
ends TLS in the middle cannot work. The route must carry the TCP connection through to the serve.

With nothing configured, a serve listens on the box's tailnet address (on a `tailscale*` interface), else on loopback.

- **Local.** On the box itself, in a shell or over ssh, run `frostline` directly. No serve, invite or open port is needed.
- **Tailnet.** Nothing to configure. `team add` and `team invite` put the box's tailnet address in the invite.
- **Your VPN or private network.** Name one address of the box, without a port, then restart the serves. As an admin:

  ```sh
  echo 192.0.2.4 | sudo tee /etc/frostline/serve-listen    # this box's LAN or VPN address
  sudo systemctl restart 'frostline-serve@*'              # restarts the serves that are on
  sudo frostline team invite NAME                         # the invite now names that address
  ```

  Every member's serve listens there, each on its own port. Let your network reach TCP 7401-7499 from the laptops and
  nothing wider. The address must be loopback, private (RFC 1918 or `fc00::/7`), link-local or in a tailnet range; with any
  other the serves do not start (`journalctl -u frostline-serve@NAME` says why). The file must be owned by root and writable
  only by root. To go back to the default, remove it and restart the serves. If laptops reach that address under another
  name, pass it with `team invite NAME --host HOST`. If the serves do not come back, the file is wrong (a mistyped address
  makes each one fail repeatedly until systemd stops retrying it, and the `*` restart then no longer brings it back). Fix
  or remove the file, then name each member:
  `sudo systemctl reset-failed frostline-serve@NAME && sudo systemctl restart frostline-serve@NAME`.
- **ssh tunnel.** For a box you can only ssh to. Leave the serve on loopback (no tailnet, no `serve-listen`), and make the
  invite for the tunnel's end on the laptop:

  ```sh
  sudo frostline team invite NAME --host 127.0.0.1        # on the box; the invite ends up naming 127.0.0.1:PORT
  ssh -N -L 7401:127.0.0.1:7401 YOU@BOX                   # on the laptop; PORT is NAME's; keep it running
  ```

  Then run the install line on the laptop. The tunnel has to be up for every command. If that local port is taken, use
  another one, for example `ssh -N -L 17401:127.0.0.1:7401 YOU@BOX`, and change two things in the install line: the
  address in its `url = ...` part to `https://127.0.0.1:17401/v1/install`, and add `--address 127.0.0.1:17401` after the
  quoted invite. A laptop that already has `frostline` runs `frostline login INVITE --address 127.0.0.1:17401`.
  `--address HOST:PORT` works for any route where the invite's address is not the one the laptop can use. The saved context
  keeps the address you gave, so keep the tunnel on the same local port; to move it, ask for a new invite.

**Not supported in 0.1: reaching a serve from the public internet.** Do not give it a public address, forward a public port
to it, or publish it through a public tunnel service. The reason: nobody has reviewed a threat model for what a stranger
can reach before showing a token (the TLS and HTTP/2 stack, the invite and client download routes, and the connection
limits, which only slow abuse down). The serve's `--i-understand-public` flag exists for lab use and is not a supported
setup; a team box's serves refuse a public address.

### Known limits (0.1 preview)

From a laptop's own `frostline` (a context, no ssh):

- **`version`, `ps` and `help` work through a context in this release.** `help` lists the laptop's verbs; `help VERB` shows
  flags. Other commands, and help topics such as `help media`, are box-only: the refusal gives the reason and the ssh form.

- **MCP `execute` and `screenshot` work through a context in this release.** A box on an older kit refuses them: use MCP over ssh,
  `claude mcp add frostline -- ssh you@BOX frostline mcp`, and `ssh you@BOX frostline screenshot - > home.png`.
- **`frostline forward --device lap1` (a device alias) works in this release** (the box's forward helper now maps your alias
  to your own device). A box still on an older kit refuses it: update the box's kit first.
- **`frostline update` through a context works in this release.** It replaces the laptop's front with the build the box
  pins (checked against the box's signed manifest); on a machine that also has the kit it follows the context you name
  (`--context NAME`) or the saved current one. With several contexts and none current it asks for
  `--context NAME`. Earlier kits refused with "does not run through a context yet": ask the admin for a fresh
  `team invite NAME` and run its install line again, which installs the box's current front.

After an upgrade from a kit that had the Python serve: stop any `frostline_serve.py serve` still running (the installer
stops it by its exact process id and logs the account; `frostline doctor --host` warns if one is left). Its tokens in
`~/.config/frostline-serve/` are dead and that folder can be deleted. The Go serve's tokens are in
`~/.config/frostline/serve` (`frostline token ls`).

People with ssh access can instead ssh in as themselves and run `frostline` on the box as usual:

```sh
frostline up MyApp                        # on your own device (named after you); the others are not blocked
frostline devices                         # every device with its owner
frostline add MyApp.app                   # filed as you/MyApp; --shared puts it there for everyone
frostline up bob/MyApp                    # someone else's app, on your device
frostline remove MyApp                    # remove an app you added
frostline down --all                      # stops your devices; an admin's stops every device on the box, others' too
claude mcp add frostline -- ssh you@BOX frostline mcp   # an agent's MCP acts as you, on your own device
frostline --device auto up MyApp          # another device of yours (you, you-2 ... you-16); shared names are refused
```

Device reads are private by default: a member's screen, tree, logs and recordings are readable by its owner only.

Files you ask for (screenshots, recordings, reports, flow output) are written as your own files. A plain
`frostline up` goes to your own device, admins included. Only root or the service user itself (and a box with no
accounts) gets the single whole-box session. Setup and update are for admins.

## Move to a fixed kit

```sh
frostline update --from ./frostline-kit.tar --sha256 HEX   # from your admin account, WITHOUT sudo; apps and data are kept
frostline update --rollback                                # back to the kit you came from
frostline --version                                        # the release (canon 4.37.9.1) and kit hash, and where its source is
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
frostline mcp --connect                   # on the box: prints the `frostline mcp install` command to run on your laptop
```

Output is JSON when piped or with `--json`; every error names the next command to run. One app runs per device at a
time (`frostline devices` lists concurrent devices and their CPU budgets; `--device NAME` or `FROSTLINE_DEVICE=NAME`
drives a specific one).
