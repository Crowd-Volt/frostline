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
- `selftest` with `msl_source_compilation.usable: false`: apps that compile Metal shaders at run time draw blank.
  Fix is `sudo apt install clang-19 llvm-19 llvm-19-dev` (ask the user; it needs sudo).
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

- Success = `"ok": true` and `"state": "ready"`. `"ui": false` or `error: launch-failed` means no first screen:
  the session is kept, so run `frostline doctor` and `frostline ui-tree` before `down`.
- First launch after install or update: 12-16 s (shared cache builds ~10-15 min in the background). Later: 8-12 s.
  `add` also does one warm launch (~20 s); `--no-warm` skips it. Do not retry `up` before it returns.
- Sessions end after 23 min by default. Long work: `frostline up MyApp --minutes 60`. Check `remaining_s` in `status`.
- `error: busy` = an app is already up on this device: `frostline down`, or use another device
  (`frostline --device d2 up MyApp`; `frostline devices` lists them).
- Relaunch without a new session: `frostline relaunch` (`--clear-state` for fresh data).
  Edit loop: `up MyApp --dev`, then `frostline relaunch --app ./MyApp.app` per new build.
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
- `--all` includes invisible nodes; leave it off unless you are debugging.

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
- Never put a password, token or key in argv, a file you commit, or your output. Launch-time secrets:
  `frostline up MyApp --secrets secrets.json --secret-env API_TOKEN=token` (a 0600 JSON file of name -> value).
- `wait-stable` times out on a blinking cursor or a spinner: use `tap-label --wait` / `find --wait` instead.
- Rotate: `frostline rotate landscape-left` (UI tests: `XCUIDevice.shared.orientation`).

## 5. Slow-motion capture of an animation

The CPU renderer may drop frames at real speed. Slow the device clock so every frame renders, then record.

```sh
frostline down; frostline up MyApp --time-scale 8 --json      # device clocks at 1/8; set at up only
frostline tap-label "Open" --no-settle                        # trigger the animation
frostline record /tmp/anim1 --seconds 1                     # 1 s of APP time (= 8 s wall)
python3 -c 'import json; s=json.load(open("/tmp/anim1/summary.json")); print({k: s.get(k) for k in ("capture_fps","missed","time_base","time_scale")})'
ffmpeg -loglevel error -pattern_type glob -i "/tmp/anim1/frames/*.png" \
  -vf "select='not(mod(n\,4))',scale=201:-1,tile=8x2" -frames:v 1 ./strip.png   # every 4th frame, 16 tiles
```

- Pick N: target fps / fps you measure at N=1 (`record --seconds 2`, read `capture_fps`), rounded up; 4-10 is typical,
  2..1000 allowed. Raise N until `capture_fps` (app time) reaches ~60 and `missed` is 0.
- Under `--time-scale` all times in `frames.json`/`summary.json` are app time (`time_base: "app"`); per-frame `wall_ms`
  and `time_scale.fps_wall` give wall time. `--seconds` is app seconds; wall time is `seconds x N` (max 600 s wall).
- `--background` then `frostline record --stop DIR` brackets an interaction; `--region x,y,w,h` counts changes in one area.
- Recordings are written as you, wherever you point them. Run `frostline down` and `up` without `--time-scale` to go back to normal speed.

## 6. Motion analysis (coming in 4.36)

`frostline motion` will read a recording and report the timeline of what moved, the fitted easing curve of a transition
and stutter (frames held too long). Not in 4.35. Until then use the slow-motion recipe and read
`frames.json` (`t_ms`, `count`) and `summary.json` (`content.new_frames`, `flicker_frames`, `missed`) yourself.

## 7. Tests (XCTest, XCUITest)

```sh
frostline test path/to/test-products --list --json             # identifiers; works without Xcode files
frostline test path/to/test-products --junit ./junit.xml --json # run the .xctestrun next to it
frostline test path/to/test-products --target MyAppUITests --max-iterations 6
frostline test --headless path/to/MyAppTests.xctest --only MyTests/testLogin   # logic bundle, no host app
```

- Running tests needs Xcode's XCTest files **once per machine**, copied from a Mac with Xcode 26.6 or later:
  `frostline setup --derive --xctest-platform DIR`, where DIR is a copy of `Xcode.app` (or its
  `Contents/Developer/Platforms/iPhoneSimulator.platform/Developer`). Without them, only `--list`.
- Test products come from a Mac (`xcodebuild build-for-testing`) or a Linux build; you need the `.xctestrun`.
- UI tests: first test ~2 min, later runs ~35 s. A UI session stops at 60 min, so split long suites:
  `--max-tests-per-session N|auto`.
- `--clear-state` works on `up`, `relaunch` and `test`; it also removes the app's keychain items (`--keep-keychain` keeps them).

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

- `--sha256` is required for a URL. The first app after an update is slower (~15 s) while caches rebuild.
- Updating to the kit you already run is a no-op and leaves nothing to roll back to.

## 10. Limits you must know

- Drawing is on the CPU (software Metal and GLES). Heavy 3D is slow; use `--time-scale` for animation work, not for speed claims.
- Apple map tiles never load: MapKit shows a grid. Map apps can crash after long panning. `--variant noindiummetal` turns Metal off.
- Known to fail on 4.35: React Native Skia canvases on Skia's Graphite renderer (blank; Ganesh apps draw), Saber (Flutter;
  blank), MapKit tiles (a grid), the camera (none). An app that opens many system connections can stop inside libxpc on a busy
  machine: send `frostline report`.
- Typing with four devices busy can need a retry. One app per device; `--device NAME` for more.
- Audio: `frostline audio --window 1 --json` (stats); `audio --mux DIR --out take.mp4`. No sound = nothing captured.
- Connect an MCP client: `frostline mcp --connect` prints the line to run **on the agent's machine**.
- Full list: `ALPHA-KNOWN-ISSUES.md` (in the kit: `/opt/frostline/docs/ALPHA-KNOWN-ISSUES.md`).
