---
name: frostline
description: Drive iOS simulator app builds on an arm64 Linux box with the `frostline` CLI. Use when you need to run an .app, read its screen as text, tap/type/swipe, record or slow down an animation, run XCTest or UI tests, or file a scrubbed bug report on a machine where `frostline` is installed.
---

# Frostline: agent cheat sheet

Frostline runs iOS simulator builds (arm64 `.app`) on arm64 Linux. One CLI, one app per device at a time.
Piped output is one JSON object per call (force with `--json`). Read `ok`, `error` and `next`; when `next` is present, run it.
Screen space is points, 402x874, origin top-left. Durations in `wait-stable`, `hold` and `key` are app time.

## 1. Setup check (always first)

```sh
frostline setup --status --json     # iOS runtime installed? (one JSON object)
frostline status --json             # a session running? state, run dir, remaining_s
frostline apps --json               # apps you can `up` by name
frostline selftest --json           # deeper check; read nested *.usable fields, not only top-level ok
```

- Runtime missing: the admin runs the kit installer (`sudo ./install-canon4.NN.sh --yes`); you cannot fix it from the CLI.
- `selftest` with `msl_source_compilation.usable: false`: apps that compile Metal shaders at run time draw blank. Fix is `sudo apt install clang-19 llvm-19 llvm-19-dev` (ask the user; it needs sudo).
- `record --video` needs `ffmpeg` on PATH (`sudo apt install ffmpeg`). Without it `summary.video` is null.

## 2. Run an app

```sh
frostline add MyApp.app                       # or MyApp.zip / build.tar.gz from a Mac; once per build
frostline add build.tar.gz --name MyApp       # pick the launch name
frostline up MyApp --json                     # waits for the first screen
frostline up MyApp --clear-state --json       # fresh install: forget the app's saved data
frostline up --app ./MyApp.app --json         # run a build without adding it
frostline data clear MyApp                    # erase saved data without launching (not `data --erase`)
```

- Success = `"ok": true` and `"state": "ready"`. `"ui": false` or `error: launch-failed` means no first screen: the session is kept, so run `frostline doctor` and `frostline ui-tree` before `down`.
- First launch after install or update: 12-16 s (shared cache builds ~10-15 min in the background). Later: 8-12 s. `add` also does one warm launch (~20 s); `--no-warm` skips it. Do not retry `up` before it returns.
- Sessions end after 23 min by default. Long work: `frostline up MyApp --minutes 60`. Check `remaining_s` in `status`.
- `error: busy` = an app is already up on this device: `frostline down`, or use another device (`frostline --device d2 up MyApp`; `frostline devices` lists them).
- `error: full` (exit 4) = the box has no room for another device. It answers at once and lists who holds each device (`holders`, with owners on a team box) and what to do (`next`): `frostline --device d2 down` one of yours, or ask.
- Relaunch without a new session: `frostline relaunch` (`--clear-state` for fresh data). Edit loop: `up MyApp --dev`, then `frostline relaunch --app ./MyApp.app` per new build.
- Stop: `frostline down` (1-2 s, no leftovers). Always `down` when finished.

## 3. See the screen (text first)

```sh
frostline ui-tree --compact --json            # visible labelled nodes: label, c (centre x,y), f (frame), button
frostline find "Sign in" --contains --json    # locate without tapping; not-found lists visible labels
frostline screenshot ./shot.png               # only when you need pixels (layout, colour, blank canvas)
frostline ocr --json                          # text drawn without accessibility labels
```

- Prefer `ui-tree` to screenshots: it is ~0.7 s, exact, and cheap in tokens. System alerts show as synthetic nodes.
- Empty tree but app "ready": take one screenshot, then `frostline logs --native --tail 40`.

## 4. Drive

```sh
frostline tap-label "Sign in" --wait 5        # by label; --contains for partial, --index N for the Nth match
frostline tap --text "Continue" --wait 5      # tree label, else OCR of the frame
frostline tap 201 437                         # a point (from ui-tree "c"); --hold 600 = long press
frostline type "user@example.com"             # into the focused field; verified against the tree
frostline type --secret < "$PASSWORD_FILE"    # secrets: stdin only, never on the command line
frostline swipe 200 700 200 200 300           # scroll down; last number = ms; --ease ease-out
frostline back                                # visible back control
frostline key return                          # also: backspace, escape, tab, arrows, ctrl+left, --count N
frostline hold 105 165 --ms 300 --to 186 110 --move-ms 500   # drag
frostline wait-stable 500 --timeout 15        # wait until 500 ms without change, before reading the tree
```

- Loop: `ui-tree` -> act -> `wait-stable` -> `ui-tree`. Do not sleep blindly.
- Permission alerts wait for a tap (`tap-label Allow`), or launch with `up --auto-allow-alerts` (CI).
- Never put a password, token or key in argv, a file you commit, or your output. Launch-time secrets: `frostline up MyApp --secrets secrets.json --secret-env API_TOKEN=token` (a 0600 JSON file of name -> value).
- `wait-stable` times out on a blinking cursor or a spinner: use `tap-label --wait` / `find --wait` instead.
- Rotate: `frostline rotate landscape-left` (UI tests: `XCUIDevice.shared.orientation`).

## 5. Slow-motion capture of an animation

The CPU renderer may drop frames at real speed. Slow the device clock so every frame renders, then record.

```sh
frostline down; frostline up MyApp --time-scale 8 --json      # device clocks at 1/8; set at up only
frostline record /tmp/anim1 --seconds 2 --background --slowmo 8   # refuses (with next) unless the session runs at 8
frostline tap-label "Open" --no-settle                        # trigger the animation
frostline record --stop /tmp/anim1                            # frames/, strip.png, motion/, summary_line
```

- `--slowmo N` captures strip + motion and requires matching `--time-scale N`; gesture and report times are app time.
- Choose N from target fps / measured `capture_fps`; 2..1000 is allowed (3..8 typical). Write recordings under `/tmp`.
- `frostline strip DIR --every MS --from MS --to MS --element LABEL` recuts/crops a recording (element crops need motion).
- To return to real speed, run `down`, then `up` without `--time-scale`.

## 6. Motion: what moved, how, and whether it stuttered

```sh
frostline motion start                           # or record --motion / --slowmo
frostline tap-label "Show card"; frostline wait-stable
frostline motion stop /tmp/m                     # moved[] labels and ids; next: analyze
frostline motion analyze /tmp/m --element "Card" --plot /tmp/card.png
frostline motion timeline /tmp/m --element "Card" --fields cx,cy,opacity
frostline motion stutter /tmp/m                  # app-clock gaps during main-thread hitches
```

- `--element` takes an accessibility label, text or identifier, or a layer id from `motion list`. Unlabelled layers (React Native, SwiftUI) show `within`: the nearest labelled ancestor; a ui-tree read at start/stop also maps labels by frame.
- `analyze` cuts each changing channel (cx, cy, w, h, opacity, sx, sy, rot) into moves and fits each: `linear`, `cubic-bezier` (control points; named when within 0.03 of ease-in / ease-out / ease-in-out / iOS default ease) or `spring` (damping_ratio, response_s, stiffness, damping, overshoot_pct). `duration_s`, `settle_s`, `residual_rms` (fraction of the move); `also_fits` when a spring and a curve fit equally; `truncated` when the export ended mid-move.
- Measured on a probe at time scale 1 and 4: durations within 3 ms, curve classes exact, spring zeta within 0.001, overshoot within 0.1 %.
- Motion driven on the main thread (JS, SwiftUI state) is sampled once per app frame; during a main-thread hitch there is no sample (that gap is what `stutter` reports). Layers per frame are capped at 2000 (`motion start --layers N`).

## 7. Tests (XCTest, XCUITest)

```sh
frostline test path/to/test-products --list --json             # identifiers; works without Xcode files
frostline test path/to/test-products --junit ./junit.xml --json # run the .xctestrun next to it
frostline test path/to/test-products --target MyAppUITests --max-iterations 6
frostline test --headless path/to/MyAppTests.xctest --only MyTests/testLogin   # logic bundle, no host app
```

- Running tests needs Xcode's XCTest files **once per machine**, copied from a Mac with Xcode 26.6 or later: `frostline setup --derive --xctest-platform DIR`, where DIR is a copy of `Xcode.app` (or its `Contents/Developer/Platforms/iPhoneSimulator.platform/Developer`). Without them, only `--list`.
- Test products come from a Mac (`xcodebuild build-for-testing`) or a Linux build; you need the `.xctestrun`.
- UI tests: first test ~2 min, later runs ~35 s. A UI session stops at 60 min, so split long suites: `--max-tests-per-session N|auto`.
- `--clear-state` works on `up`, `relaunch` and `test`; it also removes the app's keychain items (`--keep-keychain` keeps them).
- Maestro: `frostline flow app.yaml --env-file secrets.env --app-id BUNDLE_ID` supports runFlow, retry, `${VAR}`, stopApp, copyTextFrom and assertTrue; openLink needs `--variant diagverbs`. Env files are mode 600; values are redacted.

## 8. When something goes wrong

```sh
frostline doctor --json                       # explain the last launch, or check the machine (--host)
frostline logs --native --tail 40             # app stderr; --grep Error; --js for React Native
frostline report --out /tmp --json            # scrubbed .tar.gz bug bundle; prints its path
```

- `report` writes the bundle where you are (or `--out DIR`) as your file. It never uploads; give the path to the user.
- `doctor` lists the app's own errors first; known runtime noise comes last.
- An `error` without `next`: run `frostline status`, then `doctor`.

## 9. Update and roll back (run as the admin user)

```sh
frostline update --list                       # active kit and the kits kept
frostline update --from ./frostline-kit.tar --sha256 HEX   # apps and their data are kept; ~2-2.5 min first time
frostline update --rollback                   # back to the previous kit (only if update --list shows one)
frostline --version
```

- `--sha256` is required for a URL; the first app after an update is slower (~15 s). Same kit again = no-op.

## 10. Limits you must know

- Drawing is on the CPU (software Metal and GLES). Heavy 3D is slow; use `--time-scale` for animation work, not for speed claims.
- Apple map tiles never load: MapKit shows a grid. Map apps can crash after long panning. `--variant noindiummetal` turns Metal off.
- Known to fail on 4.35: React Native Skia canvases on Skia's Graphite renderer (blank; Ganesh apps draw), Saber (Flutter; blank), MapKit tiles (a grid), the camera (none). An app that opens many system connections can stop inside libxpc on a busy machine: send `frostline report`.
- Typing with four devices busy can need a retry. One app per device; `--device NAME` for more.
- How many devices fit (light apps such as Settings; heavy apps need more):
 | Box | Devices at once | What you get | |---|---|---|
  | 8 CPUs, 32 GB | up to 5 | all 5 ready in 12-26 s; from the 4th each device has 2 CPUs and swipes get less smooth (measured) |
  | 4 CPUs, 16 GB | 2 | the same rule, 5 devices per 8 CPUs (inferred) |
  | 16 CPUs, 64 GB | up to 10 | or fewer devices with 3-4 CPUs each, which is smoother (inferred) |

  More CPUs buy smoothness and devices; more RAM matters only for heavy apps or many record and test jobs (inferred).
  An idle device costs about 1 GB and 0.15 of a core (measured). `FROSTLINE_MAX_DEVICES=N` changes the limit.
- Audio: `frostline audio --window 1 --json` (stats); `audio --mux DIR --out take.mp4`. No sound = nothing captured.
- Full list: `ALPHA-KNOWN-ISSUES.md` (in the kit: `/opt/frostline/docs/ALPHA-KNOWN-ISSUES.md`).

## 11. MCP (an agent on a laptop, the device on this box)

- `frostline mcp --connect` prints the `claude mcp add ...` line to run on the laptop. Every tool takes `device`; `screenshot`
  and `strip` return images. **4.36:** `record` (run/start/stop, `slowmo`), `motion`, `strip`, `add`, `push_file`,
  `wait_for`, `report`, `double_tap`, `restart_app`, `view_url`; `up` adds `time_scale`, `clear_state`, `location`.
- Secrets: `up secrets_file=` an absolute 0600 JSON path **on the box** + `secret_env: ["VAR=NAME"]`. Never put a secret
  value in a tool argument (clients log them). Paths in arguments are box paths. `rotate` is listed only on a kit whose
  CLI has `frostline rotate` (lab 2 C170).

## 12. Watch the device live: `frostline view` (4.36)

```sh
frostline view                     # on the box: http://127.0.0.1:7447, loopback only; the token is shown once, on the terminal
ssh -L 7447:127.0.0.1:7447 BOX     # on the laptop; open http://127.0.0.1:7447/ and paste it (lost it: frostline view --new-token)
```

- Select a live device or free slot `d1`..`dN` (`--slots`, default 2); ended sessions are hidden. Open starts an app or
  `settings`; Shut down ends it. Switching/closing releases its stream.
- H.264/WebCodecs is shared per device and stops with its last viewer; new viewers get a JPEG seed and cached frames.
  Slow viewers reconnect; MJPEG is the fallback. Only presented frames are sent.
- Drag live, including hosted sheets; click the screen to type or send Return/Backspace/arrows. The text box sends a string.
- Rotate (when supported by the CLI) and Back work; Home/Lock/App Switcher are unsupported (no SpringBoard).
- T3 Code remote hosts use `kind: "remote"`, this server's `baseUrl`, and STATE/view/token; integration is proposed upstream.
- `--listen IP:PORT` changes the bind; wildcard also needs `--i-understand-public`. No exec/file/install routes.
- API: `/v1/host`, `/v1/devices`, `/v1/devices/ID/{open,close,screenshot.png,stream.avcc,stream.mjpeg,agent,input}`;
  Bearer auth, serve-sim AVCC and tags (0x03 touch, 0x04 button, 0x06 HID, 0x07 orientation, 0x10 text).
  `?touch=buffered` replays at release.

Flow secrets are redacted from text and reports. Screenshots and videos can still show secret pixels.
## 13. A shared box (several people, 4.36)

- **Team members are trusted.** Team mode keeps members from tripping over each other (own devices, own apps, refusals
  on others' devices), but any member's app or tool code can read shared state and can take over other members' devices.
  Only add people you'd give admin access to the box.
- You ssh in as yourself; your default device is yours (`devices` shows `owner`); `add` files `you/NAME`. Others' devices:
  look only (exit 2 `permission`; admins `--force`). Paths go through `frostline` (staged as you); `view`: a token each.
