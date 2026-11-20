---
name: frostline
description: Drive iOS simulator app builds on an arm64 Linux box with the `frostline` CLI. Use when you need to run an .app, read its screen as text, tap/type/swipe, check that a step worked, record or slow down an animation, run XCTest or UI tests, or file a scrubbed bug report on a machine where `frostline` is installed.
---

# Frostline: agent cheat sheet

Frostline runs iOS simulator builds (arm64 `.app`) on arm64 Linux. One CLI, one app per device at a time.
Piped output is one JSON object per call (force with `--json`). Read `ok`, `error` and `next`; when `next` is present, run it.
Screen space is points, 402x874, origin top-left. Durations are app time (`frostline help time`).
`frostline help --json` is the whole CLI (verbs, options, examples, exit codes) in one object; `frostline help VERB` is one verb.

## The loop

Change code, get it on the device, reach the screen, act, check, repeat. Make each repeated part one call, not four model turns:

```sh
frostline up MyApp --minutes 60                         # on the device (edit loop: up MyApp --dev, then relaunch --app ./MyApp.app)
frostline flow .frostline/recipes/NAME.yaml             # reach the screen: a recipe; up and status say "recipes here: ..."
frostline tap-label "Open" --expect-visible "Details"   # act and check in one call; exit 16 says what is on screen instead
frostline look                                          # what changed since your last look: changed_vs_last, changed_share
frostline ui-tree --diff                                # labels added, removed and moved since the last tree
```

The three sequences agents wrote by hand most, in one call each (MCP: `do`, `tap_label` with `then: "look"`, `flow`):

```sh
frostline do - <<'EOF'                                    # say: tap the field, type, send, check it arrived
{"steps":[{"tapOn":"Message"},{"inputText":"hello"},{"pressKey":"Enter"},{"assertVisible":"hello"}]}
EOF
frostline tap-label "Open" --expect-change && frostline look   # act, settle, look once (no wait-stable, no second look)
frostline up MyApp && frostline flow .frostline/recipes/open-dev.yaml   # reach a screen after launch: dev launcher, sign-in
```

- A recipe is a Maestro flow in the app's repository, `.frostline/recipes/NAME.yaml`: first line `# what it does`, a condition
  before each step, an assert of the screen it reaches as the last step, `${NAME}` for values (secrets: `--env-file`, mode 600).
  Scratch recipes of your own: `~/.frostline/recipes/`. `help loop` (a topic of `frostline help`; over MCP the help tool with verb `loop`) prints this block and an example file.

## 1. The first hour

```sh
frostline doctor --host --json                 # 1 install check: machine, runtime, host tools; fix what `next` says
frostline add MyApp.app                        # 2 add: once per build (.app, .zip or .tar.gz)
frostline up MyApp --minutes 60 --json         # 3 up: returns at the first screen, "state": "ready"
frostline look --json                          # 4 drive: the screen in one call (picture, labels, did it change)
frostline tap-label "Sign in" --wait 5 --expect-visible "Welcome" --step sign-in
frostline wait-for "Loading" --gone --timeout 20        # 5 check: wait on a condition, never on a clock
frostline expect --visible "Welcome" --step signed-in   #   exit 16 with a screenshot and the tree if it did not happen
frostline stats --seconds 5 --json             #   one measured window: frame rate, memory, CPU
frostline record /tmp/take --seconds 5 --video --min-frames 1 # 6 record: frames, times and video.mkv (also of a still screen)
frostline down --all --wait                    # 7 clean up: every device of yours, and proof that nothing is left
frostline run show --json                      #   afterwards: what the run was and how it ended
```

The same path from the tool itself: `frostline help first-hour` (as JSON with `--json`; over MCP the tool `first_hour`, which names the tool and arguments of each step).

- **Wait on a condition.** On screen: `wait-for LABEL` / `wait-for LABEL --gone`, `find LABEL --wait S`, `tap-label LABEL --wait S`,
  `wait-stable`. Everything else: `frostline wait --for ready | device-gone | cache-ready | background-idle | quiet [--hold S] | run-done NAME |
  file PATH` (4.37.6). Never `sleep`, never a loop around `ui-tree`, `status` or `pgrep`.
- **Check, do not guess.** Put `--expect-visible LABEL`, `--expect-gone LABEL`, `--expect-change` or `--expect-navigated`
  on the action, or run `frostline expect` after it. A step that did not happen stops there (exit 16) with the evidence. Input verbs wait until the screen has changed and is still again and say what they did in `effect`; `--strict` makes "nothing changed" a failure (exit 18 `no-effect`), `--no-wait` returns as soon as the input is delivered (4.37.6).
- **Ask the CLI.** `status` (state, `remaining_s`, the background job and when it is due), `ps` (what is up, what is left
  over), `run show` (what a run was, how it ended), `logs --run last` (a finished run's logs), `doctor`, `gc --dry-run`
  (disk). Do not read files under the state folder and do not write a newest-run finder.

## 2. Setup check

```sh
frostline doctor --host --json      # this machine: CPU, disk floor, runtime, every host tool a verb needs
frostline ps --json                 # what is up: devices, apps, time left, leftover processes
frostline gc --dry-run              # disk: what can be removed (old run records); gc --yes removes exactly that list
frostline setup --status --json     # iOS runtime installed?
frostline status --json             # a session running? state, run dir, remaining_s
frostline apps --json               # apps you can `up` by name
frostline selftest --json           # deeper check; read nested *.usable fields, not only top-level ok
```

- Runtime missing: the admin runs the kit installer (`sudo bash ./install-canon4.NN.sh --yes`); you cannot fix it from the CLI.
- `selftest` with `msl_source_compilation.usable: false`: apps that compile Metal shaders at run time draw blank. Fix is `sudo apt install clang-19 llvm-19 llvm-19-dev` (ask the user; it needs sudo).
- `record --video` needs `ffmpeg` on PATH (`sudo apt install ffmpeg`). Without it `summary.video` is null.

## 3. Run an app

```sh
frostline add build.tar.gz --name MyApp       # pick the launch name
frostline up MyApp --json                     # waits for the first screen
frostline up MyApp --clear-state --json       # fresh install: forget the app's saved data
frostline up --app ./MyApp.app --json         # run a build without adding it
frostline up MyApp --timezone America/New_York --json   # the device time zone (default: your TZ, else this machine's), 4.37.6
frostline data clear MyApp                    # erase saved data without launching
```

- Success = `"ok": true` and `"state": "ready"`. `"ui": false` or `error: launch-failed` means no first screen: the session is kept, so run `frostline doctor` and `frostline ui-tree` before `down`. An app that asks for a permission at launch is ready with the alert on screen: `"ready_by": "system-alert"`, and `ready_reason` says how to answer it (4.37.6).
- First launch after install or update: up to about a minute, once (`up` says where it is on stderr after 15 s, `status` has `progress`; a shared cache builds in the background for 10-15 min; `frostline wait --for cache-ready --timeout 1800` returns when it is in). Later: 8-12 s. `add` also does one warm launch (~20 s); `--no-warm` skips it. Do not retry `up` before it returns.
- Sessions end after 23 min by default; `--minutes N` takes any whole number from 1 to 1440 (4.37.5). Check `remaining_s` in `status`.
- `error: busy` = an app is already up on this device: `frostline down`, or use another device (`frostline --device d2 up MyApp`; `frostline devices` lists them).
- `error: full` (exit 4) = no room for another device. It lists who holds each device (`holders`) and what to do (`next`).
- Relaunch without a new session: `frostline relaunch` (`--clear-state` for fresh data). Edit loop: `up MyApp --dev`, then `frostline relaunch --app ./MyApp.app` per new build.
- Stop: `frostline down` (1-2 s). End of a job: `frostline down --all --wait` stops every device of yours and reports anything left (4.37.6).

## 4. See the screen (text first)

```sh
frostline look --json                         # one call: PNG path, labels top to bottom, changed_vs_last, blank_pct, verdict
frostline ui-tree --compact --json            # visible labelled nodes: label, c (centre x,y), f (frame), button
frostline ui-tree --text                      # the same as readable rows, also in a pipe
frostline find "Sign in" --contains --json    # locate without tapping; not-found lists visible labels
frostline screenshot ./shot.png               # only when you need pixels (layout, colour, blank canvas)
frostline screenshot ./shot3x.png --native    # at the app's own scale (1206x2622: 3x is the default)
frostline ocr --json                          # text drawn without accessibility labels
```

- After an action, `look` answers "did anything change, and what is on screen now" (verdict ok / unchanged / blank). Prefer `ui-tree` or `look` to bare screenshots: exact and cheap in tokens. System alerts show as synthetic nodes.
- Empty tree but app "ready": `frostline look`, then `frostline logs --native --tail 40`.

## 5. Drive, wait and check

```sh
frostline tap-label "Sign in" --wait 5        # by label; --contains for partial, --index N for the Nth match
frostline tap --text "Continue" --wait 5      # tree label, else OCR of the frame
frostline tap 201 437 --expect-change         # a point (from ui-tree "c"); --hold 600 = long press
frostline type "user@example.com"             # into the focused field; verified against the tree
frostline type --secret < "$PASSWORD_FILE"    # secrets: stdin only, never on the command line
frostline swipe 200 700 200 200 300           # scroll down; last number = ms; --ease ease-out
frostline back                                # ok only if the app navigated (else not-navigated, exit 15)
frostline key return                          # also: backspace, escape, tab, arrows, ctrl+left, --count N
frostline hold 105 165 --ms 300 --to 186 110 --move-ms 500   # drag
frostline wait-for "Done" --timeout 30        # a label appears (--gone: disappears); app seconds
frostline wait-stable 500 --timeout 15        # 500 ms without change, before reading the tree
frostline wait-stable 500 --or-after 5        # a screen that never stops (map, video, game): ok after 5 s with "still": false
frostline expect --navigated --step open-detail   # another screen than before; also --visible, --gone, --change
```

- Loop: `look` or `ui-tree` -> act with `--expect-*` -> `wait-for` / `wait-stable` -> `look`.
- A failed expectation (exit 16) names the step, saves a screenshot and the tree, and says what is on screen instead. A screen without labels: `frostline expect --pixel 0,300,402,300=ff3b30~40@1 --step map-drawn` (a colour test). `frostline tap-label "Open" --strict` fails when nothing changed; `--settle-timeout 4s` bounds the wait after an input; `frostline flow app.yaml --strict` fails the flow at an input step that left the screen unchanged (4.37.6).
- `wait-stable` times out on a blinking cursor or a spinner: use `wait-for`, `tap-label --wait` or `find --wait` there, or `--or-after S`: the answer then says what is moving (`animating`, `moving_pct`, `moving_labels`); `--ignore X,Y,W,H` leaves a region out, `--region X,Y,W,H` watches only one, `--whole` counts a spinner as motion (4.37.6).
- Permission alerts wait for a tap (`tap-label Allow`), or launch with `up --auto-allow-alerts` (CI).
- Never put a password, token or key in argv, a file you commit, or your output. Launch-time secrets: `frostline up MyApp --secrets secrets.json --secret-env API_TOKEN=token` (a 0600 JSON file of name -> value).
- Rotate: `frostline rotate landscape-left` (UI tests: `XCUIDevice.shared.orientation`).
- Time units: `800`, `800ms`, `1.5s`, `app:4s`, `wall:64s`. On a slowed device every duration is app time and each result echoes both (`frostline help time`, 4.37.5).

## 6. Record, and slow time down for animations

```sh
frostline record /tmp/take --seconds 5 --video                # every presented frame, its time, video.mkv
frostline record /tmp/take3x --native --seconds 5 --video     # at the app's own scale (3x by default), 4.37.5
frostline down; frostline up MyApp --time-scale 8 --json      # device clocks at 1/8; set at up only
frostline record /tmp/anim1 --seconds 2 --background --slowmo 8   # refuses (with next) unless the session runs at 8
frostline tap-label "Open" --no-settle                        # trigger the animation
frostline record --stop /tmp/anim1                            # frames/, strip.png, motion/, summary_line
```

- Drawing is on the CPU, so frames can drop at real speed; `--time-scale N` (2..1000, 3..8 typical) lets every frame render. **A take, start to finish (recipe).** 1. Decide what you need: for a check you almost never need video. `frostline record DIR --seconds 20 --background` (presented frames, 402x874, as small as 1 MB each; a 95 s take fits the default `--max-mb`) then the actions, then `frostline record --stop DIR`: the summary has frames, the change timeline, `pace_line` and the contact strip; `frostline motion analyze DIR` gives duration, curve, overshoot and stutter per element in a few hundred bytes. 2. Add `--video` only when a person will watch. 3. `--native` records at the app's own scale and is the expensive option: 3x frames are 12.6 MB each and cost 56 ms of render each, so a take stops by itself at `--max-mb` (default 4096, about 330 frames) with `ended_by: max_mb` and a playable `video.mkv`; `--native --scale 2` costs 16 to 27 ms and 5.6 MB a frame, so it holds about 730 frames: 28 s of constant motion, 45 s of a list scrolled by hand (measured). Raise `--max-mb` only after `record` has printed the arithmetic (frames x MB, host seconds). 4. Under `--time-scale N` a take of A app seconds costs A x N host seconds (the cap is 600), and `--minutes` stays host minutes: `up` and `status` show both clocks; a take that cannot fit is refused up front with what does fit. 5. A video is encoded while the take runs (`encode` in the result: frames encoded, frames the encoder could not keep up with, CPU per frame); a take that stops for any reason, including the session ending, keeps a finished file. 6. Pass `--fps 15` (or `--every N`) to cap the frame rate in app time. 7. Fetch with MCP `record` `fetch: true`, never by guessing a path on the box.
- `--slowmo N` captures strip + motion and requires matching `--time-scale N`. The installed CLI writes recordings where you have access. On a shared box, use MCP `record` with a short name or omit `dir` to use `/var/tmp/frostline-stage-UID/mcp/records`. Pass `fetch: true` when recording or stopping, or call `record` again with `action: fetch` and the returned directory to retrieve a clip up to 8 MiB and its contact sheet. `frostline record /tmp/take2 --seconds 5 --start-on-motion --background` starts the clock at the first new frame; `frostline record --status /tmp/take2` says state, frames written and last present age; a take in which the screen never changed is the error `still` (exit 17, the take is kept, `--min-frames 1` allows it); `record --stop DIR` on a take that has already ended prints its result again with `already_ended: true` (4.37.6). To share MP4, add `--video-format mp4`. Add `--trim-idle 1.5` to cap individual still holds in the encoded video at 1.5 app seconds. The take keeps its original frame timings. MCP takes `video_format` and `trim_idle`.
- `frostline strip DIR --every 100 --from 0 --to 800 --element "Card"` recuts or crops a recording (element crops need motion). A `--native` take's summary has `pace` and `pace_line`: frames presented against a 60 fps motion, the longest hold, and the `--time-scale` to try. One command from a flow to a clip: `frostline capture /tmp/clip --app MyApp --flow pan.yaml --fps 60` (rehearses, picks the time scale, records, encodes; `--setup FLOW --check "visible:Search"` reaches a screen first), 4.37.6.
- Audio: `frostline audio --window 1 --json` (stats); `audio --mux DIR --out take.mp4`. No sound = nothing captured.
- Frame rate, memory and CPU: `frostline stats --seconds 5` (4.37.6). The app's own frame rate needs a Metal app started with `frostline up Game --framestats`; the `display` numbers are what the screen showed, not the app's rate.

## 7. Motion: what moved, how, and whether it stuttered

```sh
frostline motion start                           # or record --motion / --slowmo
frostline tap-label "Show card"; frostline wait-stable
frostline motion stop /tmp/m                     # moved[] labels and ids; next: analyze
frostline motion analyze /tmp/m --element "Card" --plot /tmp/card.png
frostline motion timeline /tmp/m --element "Card" --fields cx,cy,opacity
frostline motion stutter /tmp/m                  # app-clock gaps during main-thread hitches
```

- `--element` takes an accessibility label, text or identifier, or a layer id from `motion list`. Unlabelled layers (React Native, SwiftUI) show `within`: the nearest labelled ancestor.
- `analyze` cuts each changing channel (cx, cy, w, h, opacity, sx, sy, rot) into moves and fits each: `linear`, `cubic-bezier` (control points, named when close to a standard curve) or `spring` (damping_ratio, response_s, overshoot_pct), with `duration_s`, `settle_s`, `residual_rms`; `truncated` when the export ended mid-move.
- Motion driven on the main thread (JS, SwiftUI state) is sampled once per app frame; a main-thread hitch leaves a gap, which is what `stutter` reports. Layers per frame are capped at 2000 (`motion start --layers N`).

## 8. Tests (XCTest, XCUITest)

```sh
frostline test path/to/test-products --list --json             # identifiers; works without Xcode files
frostline test path/to/test-products --junit ./junit.xml --json # run the .xctestrun next to it
frostline test path/to/test-products --target MyAppUITests --max-iterations 6
frostline test --headless path/to/MyAppTests.xctest --only MyTests/testLogin   # logic bundle, no host app
```

- Running tests needs Xcode's XCTest files **once per machine**, copied from a Mac with Xcode 26.6 or later: `frostline setup --derive --xctest-platform DIR`, where DIR is a copy of `Xcode.app`. Without them, only `--list`.
- Test products come from a Mac (`xcodebuild build-for-testing`) or a Linux build; you need the `.xctestrun`.
- UI tests: first test ~2 min, later runs ~35 s. A UI session stops at 60 min, so split long suites: `--max-tests-per-session N|auto`. XCUITest sees and answers system alerts (4.37.5).
- `--clear-state` works on `up`, `relaunch` and `test`; it also removes the app's keychain items (`--keep-keychain` keeps them).
- Maestro: inline, no file: MCP `do` takes the steps as written, `{"steps": [{"tapOn": "Continue"}, {"assertVisible": "Welcome"}]}`; `flow` takes a file on the box (or `yaml` text on the MCP `flow` tool), never `-`, and says "no such file, or not readable by you" for a path that is absent or not yours. `frostline flow app.yaml --env-file secrets.env --app-id BUNDLE_ID` supports runFlow, retry, `${VAR}`, stopApp, copyTextFrom and assertTrue. Waits inside a flow are conditions (`extendedWaitUntil`, `assertVisible`), not sleeps. Env files are mode 600; values are redacted.
  Frostline flows can require a label to appear before it disappears with `extendedWaitUntil: {notVisible: Loading, appearWithin: 2000, timeout: 10000}`. Durations are in app milliseconds.

## 9. When something goes wrong

```sh
frostline doctor --json                       # explain the last launch; --host checks the machine instead
frostline run show --json                     # the last run as one object: how it started, how it ended, which logs it kept
frostline logs --native --tail 40             # app stderr; --grep Error; --js for React Native
frostline logs --run last --native --tail 40  # the same for a run that has ended (run list names older ones)
frostline logs --service list                 # device services that logged; --launcher = what the launcher wrote
frostline status --json                       # is the session still there, and for how long
frostline report --out /tmp --json            # scrubbed .tar.gz bug bundle; prints its path
```

- Every error says why and what to run next (`next`). A failed launch says the launcher's own last line. An `error` without `next`: `frostline status`, then `doctor`.
- `error: disk` (exit 9, free space is under the floor `doctor --host` shows): `frostline gc --dry-run`, then `frostline gc --yes` (`touch RUN/PINNED` keeps a run).
- `doctor` lists the app's own errors first; known runtime noise comes last.
- `report` writes the bundle where you are (or `--out DIR`) as your file. It never uploads; give the path to the user.
- A command that hangs: every verb takes `--deadline S` (wall seconds) and fails with `timeout` (exit 5) instead. On verbs that wait for a condition (`wait-for`, `expect`, `wait`, `wait-stable`) `--timeout` is that condition's limit; on the others it is the same option as `--deadline`. To bound an `--expect-*` check use `--expect-timeout`, a label wait `--wait` (4.37.6; `--timeout` alone since 4.37.5).

## 10. Update and roll back (run as the admin user, without sudo)

```sh
frostline update --list                       # active kit and the kits kept
frostline update --from ./frostline-kit.tar --sha256 HEX   # apps and their data are kept; ~2-2.5 min first time
frostline update --rollback                   # back to the previous kit (only if update --list shows one)
frostline --version
```

## 11. Limits you must know

- Drawing is on the CPU (software Metal and GLES). Heavy 3D is slow; use `--time-scale` for animation work, not for speed claims.
- Apple map tiles never load: MapKit shows a grid. `--variant noindiummetal` turns Metal off. No camera.
- Typing with four devices busy can need a retry. One app per device; `--device NAME` for more.
- Devices at once (light apps; heavy apps need more): 8 CPUs / 32 GB: up to 5 (from the 4th, each has 2 CPUs and swipes get
  less smooth); 4 CPUs / 16 GB: 2; 16 CPUs / 64 GB: up to 10. An idle device costs about 1 GB and 0.15 of a core.
- Full list: `ALPHA-KNOWN-ISSUES.md` (in the kit: `/opt/frostline/docs/ALPHA-KNOWN-ISSUES.md`).

## 12. MCP (an agent on a laptop, the device on the Linux machine)

- After installing the laptop client, run the command printed by `frostline mcp --connect`: `frostline mcp install --client claude --device NAME`. It registers the MCP server and installs this skill in Claude Code. Every tool takes `device`; each tool's
  description ends with one working example. The tools mirror the verbs: `up`, `ui_tree`, `tap_label`, `wait_for`, `expect`
  (4.37.5), `record`, `logs`, `doctor`, `report`, `down`, and `help` (the whole CLI as JSON, or `verb: "time"`).
  Start with `first_hour` (4.37.6): the first-hour path as tool calls.
  4.37.6: `look`, `wait`, `stats`, `ps`, `down_all`, `run_show`, `run_list`, `gc_plan`, and `logs` with `run` / `service`; input tools take `strict` / `no_wait` and return `effect`, `wait_stable` takes `or_after`, `expect` takes `pixel`, `record` takes `start_on_motion`, `up` takes `timezone`.
- Same rules as the CLI: wait with `wait` / `wait_for` / `find` + `wait`, check with `expect` and `look`, read `ok` / `error` / `next`.
- Paths in arguments are paths on the Linux machine, not on yours. Secrets: `up secrets_file=` an absolute 0600 JSON path
  there + `secret_env: ["VAR=NAME"]`. Never put a secret value in a tool argument (clients log them).

## 13. Watch the device live: `frostline view`

```sh
frostline view                     # http://127.0.0.1:7447, loopback only; the token is shown once, on the terminal
ssh -L 7447:127.0.0.1:7447 BOX     # on the laptop; open http://127.0.0.1:7447/ and paste it (lost it: frostline view --new-token)
```

- The default page is watch only. It shows the agent’s last action, stream health and the last frame after the session ends. Open `/classic` for the existing interactive viewer, where you can select a device, click, drag and type.
- `--listen IP:PORT` changes the bind; a wildcard also needs `--i-understand-public`. No exec, file or install routes.

## 14. A shared box (several people)

- **Team members are trusted.** Team mode keeps members from tripping over each other (own devices, own apps, refusals
  on others' devices), but any member's app or tool code can read shared state. Only add people you'd give admin access.
- You ssh in as yourself; your default device is yours (`devices` shows `owner`); `add` files `you/NAME`. Others' devices:
  look only (exit 2 `permission`). Screenshots, recordings and reports are written as your own files.

## 15. What ships in which release

`frostline --version` names your release. Verbs and options newer than it are refused with a usage error and a hint.

| Since | Verbs and options |
|---|---|
| 4.37.7 | `client` installs the laptop CLI on kits that include it. `mcp install` registers Claude Code and copies the skill. |
| 4.37.6 | `wait --for`; `look`; `stats` and `up --framestats`; `ps`; `down --all --wait`; `run show` / `run list`; `logs --run`, `--service`, `--launcher`; `gc`; `ui-tree --text`; `doctor --host` lists the disk floor and host tools; MCP `look`, `wait`, `stats`, `ps`, `down_all`, `run_show`, `run_list`, `gc_plan`; `--deadline` on every verb; `status` `progress` during a launch; a flow result says when it left its device up; `help first-hour` and MCP `first_hour`; `report` hides typed text and `--app-arg` values in the call record; `capture`; `record --status`, `--start-on-motion`, `--min-frames`, `pace_line` in a native take's summary, `--stop` on an ended take; `--strict` / `--no-wait` / `--settle-timeout` on input verbs and `effect` in their result; `wait-stable --or-after`, `--region`, `--ignore`, `--whole`; `expect --pixel`; `flow --strict`; `up --timezone`; `ready_by: system-alert`; exit 17 `still`, 18 `no-effect` |
| 4.37.5 | `expect`; `--expect-visible` / `--expect-gone` / `--expect-change` / `--expect-navigated` on input verbs; time units and `help time`; `help VERB`, `help --all`, `help --json`; `--timeout` on every verb; `up --minutes N` (1 to 1440); `record --native`; MCP `expect` and `help` |
| earlier | everything else on this page |

Flow secrets are redacted from text and reports. Screenshots and videos can still show secret pixels.
