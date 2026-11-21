---
name: frostline
description: Drive iOS simulator app builds on an arm64 Linux box with the `frostline` CLI. Use when you need to run an .app, read its screen as text, tap/type/swipe, check that a step worked, record or slow down an animation, run XCTest or UI tests, or file a scrubbed bug report on a machine where `frostline` is installed.
---

# Frostline: agent cheat sheet

Frostline runs iOS simulator builds (arm64 `.app`) on arm64 Linux. One CLI, one app per device at a time.
One agent = one session = its own device (shell: `eval $(frostline session start)`); calls without `--device` go to it. It ends 2 min after the agent leaves (`--keep`). `up --from DEVICE` copies a stopped device's login.
Piped output is one JSON object per call (force with `--json`). Read `ok`, `error` and `next`; when `next` is present, run it.
Screen space is points, 402x874, origin top-left. Durations are app time (`frostline help time`).
`frostline help --json` is the whole CLI (verbs, options, examples, exit codes) in one object; `frostline help VERB` is one verb.

## The loop

Change code, get it on the device, reach the screen, act, check, repeat. Make each repeated part one call, not four model turns:

```sh
frostline dev                                           # from a fresh session: app running, services up, on the screen you work on (`project status` says what exists)
frostline recipe NAME                                   # reach a screen with a recipe kept in the repository (`recipe list`)
frostline type "hello" --into "Message" --submit        # tap the field unless it has focus, type, press return; a password field is "<secure field>"
frostline tap-label "Open" --expect-visible "Details"   # act and check in one call; exit 16 says what is on screen instead
frostline look --diff                                    # what changed since your last look; --save-baseline NAME, then --diff baseline:NAME --mask status-bar
frostline svc up backend --port auto --ready http://127.0.0.1:${PORT}/health -- ./run-backend.sh   # detached, as you; `job run NAME -- CMD` to its end; down stops them
```

A recipe is a Maestro flow, `.frostline/recipes/NAME.yaml` in the app's repository: first line `# what it does`, an assert of the screen
it reaches as the last step, `${NAME}` for values (secrets: `--env-file`, mode 600). `.frostline/project.yaml` names `app:` and
`default_recipe:`. `help loop` (over MCP the help tool, verb `loop`) prints the rest, with an example file.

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

- Wait on a condition (`wait-for`, `tap-label --wait`, `wait-stable`, or `wait --for ready|device-gone|cache-ready|background-idle|quiet|run-done NAME|file PATH`). Check with `--expect-visible|gone|change|navigated` on the action or `frostline expect` (exit 16 with evidence). Input settles by default. Use `--strict` to fail on no effect or `--no-wait` to return after delivery. Ask the CLI (`status`, `ps`, `run show`, `logs --run last`, `doctor`, `gc --dry-run`). If a step fails, read `next`, then run `frostline doctor` or see `help trouble` and `help check`.

## 2. Run an app

```sh
frostline add build.tar.gz --name MyApp       # pick the launch name
frostline up MyApp --json                     # waits for the first screen
frostline up MyApp --clear-state --json       # fresh install: forget the app's saved data
frostline up --app ./MyApp.app --json         # run a build without adding it
frostline up MyApp --timezone America/New_York --json   # the device time zone (default: your TZ, else this machine's), 4.37.6
frostline data clear MyApp                    # erase saved data without launching
```

- Success = `"ok": true` and `"state": "ready"`. `"ui": false` or `error: launch-failed` means no first screen: the session is kept, so run `frostline doctor` and `frostline ui-tree` before `down`. An app that asks for a permission at launch is ready with the alert on screen: `"ready_by": "system-alert"`, and `ready_reason` says how to answer it (4.37.6).
- First launch can take a minute. Read stderr or `status` for progress. Use `frostline wait --for cache-ready --timeout 1800` for the shared cache. `add --no-warm` skips the warm launch.
- Sessions end after 23 min by default; `--minutes N` takes any whole number from 1 to 1440 (4.37.5). Check `remaining_s` in `status`.
- `error: busy` = an app is already up on this device: `frostline down`, or use another device (`frostline devices` lists them).
- Services and jobs belong to their device. A `shared: true` service starts once, stops with its last device; `svc down --every-device` stops yours.
- `error: full` (exit 4) = no room for another device. It lists who holds each device (`holders`) and what to do (`next`).
- Relaunch in place with `frostline relaunch`. For new builds, use `up MyApp --dev` and `frostline relaunch --app ./MyApp.app`.
- Stop: `frostline down` (1-2 s). End of a job: `frostline down --all --wait` stops every device of yours and reports anything left (4.37.6).

## 3. See the screen (text first)

```sh
frostline look --json                         # one call: PNG path, labels top to bottom, changed_vs_last, blank_pct, verdict
frostline ui-tree --compact --json            # visible labelled nodes: label, c (centre x,y), f (frame), button
frostline ui-tree --text                      # the same as readable rows, also in a pipe
frostline find "Sign in" --contains --json    # locate without tapping; not-found lists visible labels
frostline screenshot ./shot.png               # only when you need pixels (layout, colour, blank canvas)
frostline screenshot ./shot3x.png --native    # at the app's own scale (1206x2622: 3x is the default)
frostline ocr --json                          # text drawn without accessibility labels
```

- After an action, `look` gives the visible labels and an ok, unchanged or blank verdict. System alerts appear as synthetic nodes.
- Empty tree but app "ready": `frostline look`, then `frostline logs --native --tail 40`.

## 4. Drive, wait and check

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
- Exit 16 saves the failed step, screenshot and tree. Pixel check: `frostline expect --pixel 0,300,402,300=ff3b30~40@1 --step map-drawn`. Use `--settle-timeout 4s` to bound an action wait, and `frostline flow FLOW --strict` to require a change after each action.
- For moving screens use a label wait or `wait-stable --or-after S`. Focus with `--region X,Y,W,H`, leave out an area with `--ignore X,Y,W,H`, or use `--whole` to include the status bar.
- Permission alerts wait for a tap (`tap-label Allow`), or launch with `up --auto-allow-alerts` (CI).
- Rotate: `frostline rotate landscape-left` (UI tests: `XCUIDevice.shared.orientation`).
- Time units: `800`, `800ms`, `1.5s`, `app:4s`, `wall:64s`. On a slowed device every duration is app time and each result echoes both (`frostline help time`, 4.37.5).

## 5. Record, and slow time down for animations

Check with numbers, not video: `frostline record DIR --seconds 20 --background`, act, then `frostline record --stop DIR` returns frames, the change timeline, `pace_line` and a contact strip; `frostline motion` gives duration and curve per element. Add `--video` only when a person will watch.
- Native 3x writes 12.6 MB per present. `--native --scale 2` uses 5.6 MB. `--fps` limits kept frames and video. A slowed take of A app seconds costs A x N host seconds (cap 600). `--minutes` is host minutes.
- MCP `record` with `fetch: true` returns the clip and contact sheet. Recut with `frostline strip DIR --every 100 --element "Card"`. See `frostline help record` for the flags.

## 6. Limits you must know

- Drawing is on the CPU (software Metal and GLES). Heavy 3D is slow; use `--time-scale` for animation work, not for speed claims.
- Apple map tiles never load: MapKit shows a grid. `--variant noindiummetal` turns Metal off. No camera.
- Typing with four devices busy can need a retry.
- Devices at once (light apps; heavy apps need more): 8 CPUs / 32 GB: up to 5 (from the 4th, each has 2 CPUs and swipes get
  less smooth); 4 CPUs / 16 GB: 2; 16 CPUs / 64 GB: up to 10. An idle device costs about 1 GB and 0.15 of a core.
- Full list: `ALPHA-KNOWN-ISSUES.md` (in the kit: `/opt/frostline/docs/ALPHA-KNOWN-ISSUES.md`).

## 7. More, by topic

`frostline help TOPIC` (MCP `help` with `verb: TOPIC`): `check` (is the machine ready), `trouble` (when something goes wrong), `record` (every flag and the recipe), `motion`, `test` (XCTest and XCUITest), `update`, `mcp`, `view` (the live page), `shared` (a team box), `releases` (which release added what).
Maestro: inline, no file. MCP `do` takes `{"steps":[{"tapOn":"Open"},{"assertVisible":"Details"}]}`. For a file on the box use `frostline flow FILE.yaml`. UI tests: `help test` first (the XCTest prerequisites). `--time-scale N` is set at `up` only; a take of A app seconds costs A x N host seconds.
App and input paths are on the Linux machine. With the SSH laptop client, point MCP `cli` record at a laptop folder. Use the same folder to stop a background recording. Secrets: `up secrets_file=` an absolute 0600 JSON path there + `secret_env: ["VAR=NAME"]`; never put a secret value in a tool argument (clients log them). Flow secrets are redacted from text and reports; screenshots and videos can still show secret pixels.
