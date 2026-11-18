---
name: frostline
description: Drive iOS simulator app builds on an arm64 Linux box with the `frostline` CLI. Use when you need to run an .app, read its screen as text, tap/type/swipe, check that a step worked, record or slow down an animation, run XCTest or UI tests, or file a scrubbed bug report on a machine where `frostline` is installed.
---

# Frostline: agent cheat sheet

Frostline runs iOS simulator builds (arm64 `.app`) on arm64 Linux. One CLI, one app per device at a time.
Piped output is one JSON object per call (force with `--json`). Read `ok`, `error` and `next`; when `next` is present, run it.
Screen space is points, 402x874, origin top-left. Durations are app time (`frostline help time`).
`frostline help --json` is the whole CLI (verbs, options, examples, exit codes) in one object; `frostline help VERB` is one verb.

## 1. The first hour

```sh
frostline doctor --host --json                 # 1 install check: machine, runtime, host tools; fix what `next` says
frostline add MyApp.app                        # 2 add: once per build (.app, .zip or .tar.gz)
frostline up MyApp --minutes 60 --json         # 3 up: returns at the first screen, "state": "ready"
frostline ui-tree --compact --json             # 4 drive: read the screen as text, then act on a label
frostline tap-label "Sign in" --wait 5 --expect-visible "Welcome" --step sign-in
frostline wait-for "Loading" --gone --timeout 20        # 5 check: wait on a condition, never on a clock
frostline expect --visible "Welcome" --step signed-in   #   exit 16 with a screenshot and the tree if it did not happen
frostline record /tmp/take --seconds 5 --video # 6 record: frames, times and video.mkv
frostline down                                 # 7 clean up: always; `frostline status` then shows no session
```

Three rules that replace most helper scripts:

- **Wait on a condition.** `wait-for LABEL` / `wait-for LABEL --gone`, `find LABEL --wait S`, `tap-label LABEL --wait S`,
  `wait-stable` (screen still). Never `sleep`, never a loop around `ui-tree`.
- **Check, do not guess.** Put `--expect-visible LABEL`, `--expect-gone LABEL`, `--expect-change` or `--expect-navigated`
  on the action, or run `frostline expect` after it. A step that did not happen stops there (exit 16) with the evidence.
- **Ask the CLI.** `status` (state, `remaining_s`), `doctor` (why a launch failed), `logs` (the app's output). Do not read
  files under the state folder.

## 2. Setup check

```sh
frostline doctor --host --json      # this machine: CPU, disk, runtime, host tools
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
frostline data clear MyApp                    # erase saved data without launching
```

- Success = `"ok": true` and `"state": "ready"`. `"ui": false` or `error: launch-failed` means no first screen: the session is kept, so run `frostline doctor` and `frostline ui-tree` before `down`.
- First launch after install or update: 12-16 s (a shared cache builds in the background for 10-15 min). Later: 8-12 s. `add` also does one warm launch (~20 s); `--no-warm` skips it. Do not retry `up` before it returns.
- Sessions end after 23 min by default; `--minutes N` takes any whole number from 1 to 1440 (4.37.5). Check `remaining_s` in `status`.
- `error: busy` = an app is already up on this device: `frostline down`, or use another device (`frostline --device d2 up MyApp`; `frostline devices` lists them).
- `error: full` (exit 4) = no room for another device. It lists who holds each device (`holders`) and what to do (`next`).
- Relaunch without a new session: `frostline relaunch` (`--clear-state` for fresh data). Edit loop: `up MyApp --dev`, then `frostline relaunch --app ./MyApp.app` per new build.
- Stop: `frostline down` (1-2 s, no leftovers).

## 4. See the screen (text first)

```sh
frostline ui-tree --compact --json            # visible labelled nodes: label, c (centre x,y), f (frame), button
frostline find "Sign in" --contains --json    # locate without tapping; not-found lists visible labels
frostline screenshot ./shot.png               # only when you need pixels (layout, colour, blank canvas)
frostline screenshot ./shot3x.png --native    # at the app's own scale (1206x2622 after up --scale 3)
frostline ocr --json                          # text drawn without accessibility labels
```

- Prefer `ui-tree` to screenshots: it is ~0.7 s, exact, and cheap in tokens. System alerts show as synthetic nodes.
- Empty tree but app "ready": take one screenshot, then `frostline logs --native --tail 40`.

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
frostline expect --navigated --step open-detail   # another screen than before; also --visible, --gone, --change
```

- Loop: `ui-tree` -> act with `--expect-*` -> `wait-for` / `wait-stable` -> `ui-tree`.
- A failed expectation (exit 16) names the step, saves a screenshot and the tree, and says what is on screen instead.
- `wait-stable` times out on a blinking cursor or a spinner: use `wait-for`, `tap-label --wait` or `find --wait` there.
- Permission alerts wait for a tap (`tap-label Allow`), or launch with `up --auto-allow-alerts` (CI).
- Never put a password, token or key in argv, a file you commit, or your output. Launch-time secrets: `frostline up MyApp --secrets secrets.json --secret-env API_TOKEN=token` (a 0600 JSON file of name -> value).
- Rotate: `frostline rotate landscape-left` (UI tests: `XCUIDevice.shared.orientation`).
- Time units: `800`, `800ms`, `1.5s`, `app:4s`, `wall:64s`. On a slowed device every duration is app time and each result echoes both (`frostline help time`, 4.37.5).

## 6. Record, and slow time down for animations

```sh
frostline record /tmp/take --seconds 5 --video                # every presented frame, its time, video.mkv
frostline record /tmp/take3x --native --seconds 5 --video     # at the app's own scale (3x after up --scale 3), 4.37.5
frostline down; frostline up MyApp --time-scale 8 --json      # device clocks at 1/8; set at up only
frostline record /tmp/anim1 --seconds 2 --background --slowmo 8   # refuses (with next) unless the session runs at 8
frostline tap-label "Open" --no-settle                        # trigger the animation
frostline record --stop /tmp/anim1                            # frames/, strip.png, motion/, summary_line
```

- Drawing is on the CPU, so frames can drop at real speed; `--time-scale N` (2..1000, 3..8 typical) lets every frame render.
- `--slowmo N` captures strip + motion and requires matching `--time-scale N`. Write recordings under `/tmp` or your home.
- `frostline strip DIR --every 100 --from 0 --to 800 --element "Card"` recuts or crops a recording (element crops need motion).
- Audio: `frostline audio --window 1 --json` (stats); `audio --mux DIR --out take.mp4`. No sound = nothing captured.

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
- Maestro: `frostline flow app.yaml --env-file secrets.env --app-id BUNDLE_ID` supports runFlow, retry, `${VAR}`, stopApp, copyTextFrom and assertTrue. Waits inside a flow are conditions (`extendedWaitUntil`, `assertVisible`), not sleeps. Env files are mode 600; values are redacted.

## 9. When something goes wrong

```sh
frostline doctor --json                       # explain the last launch; --host checks the machine instead
frostline logs --native --tail 40             # app stderr; --grep Error; --js for React Native
frostline status --json                       # is the session still there, and for how long
frostline report --out /tmp --json            # scrubbed .tar.gz bug bundle; prints its path
```

- Every error says why and what to run next (`next`). An `error` without `next`: `frostline status`, then `doctor`.
- `doctor` lists the app's own errors first; known runtime noise comes last.
- `report` writes the bundle where you are (or `--out DIR`) as your file. It never uploads; give the path to the user.
- A command that hangs: every verb takes `--timeout S` and fails with `timeout` (exit 5) instead (4.37.5).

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

- `frostline mcp --connect` prints the `claude mcp add ...` line to run on the laptop. Every tool takes `device`; each tool's
  description ends with one working example. The tools mirror the verbs: `up`, `ui_tree`, `tap_label`, `wait_for`, `expect`
  (4.37.5), `record`, `logs`, `doctor`, `report`, `down`, and `help` (the whole CLI as JSON, or `verb: "time"`).
- Same rules as the CLI: wait with `wait_for` / `find` + `wait`, check with `expect`, read `ok` / `error` / `next`.
- Paths in arguments are paths on the Linux machine, not on yours. Secrets: `up secrets_file=` an absolute 0600 JSON path
  there + `secret_env: ["VAR=NAME"]`. Never put a secret value in a tool argument (clients log them).

## 13. Watch the device live: `frostline view`

```sh
frostline view                     # http://127.0.0.1:7447, loopback only; the token is shown once, on the terminal
ssh -L 7447:127.0.0.1:7447 BOX     # on the laptop; open http://127.0.0.1:7447/ and paste it (lost it: frostline view --new-token)
```

- Pick a live device or a free slot; Open starts an app, Shut down ends it. Drag, click and type on the picture.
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
| 4.37.5 | `expect`; `--expect-visible` / `--expect-gone` / `--expect-change` / `--expect-navigated` on input verbs; time units and `help time`; `help VERB`, `help --all`, `help --json`; `--timeout` on every verb; `up --minutes N` (1 to 1440); `record --native`; MCP `expect` and `help` |
| earlier | everything else on this page |

Flow secrets are redacted from text and reports. Screenshots and videos can still show secret pixels.
