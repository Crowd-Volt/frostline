---
name: frostline
description: Drive iOS simulator app builds on an arm64 Linux box with the `frostline` CLI. Use when you need to run an .app, read its screen as text, tap/type/swipe, check that a step worked, record or slow down an animation, run XCTest or UI tests, or file a scrubbed bug report on a machine where `frostline` is installed.
---

# Frostline: agent cheat sheet

Frostline runs iOS simulator builds (arm64 `.app`) on arm64 Linux. One CLI, one app per device at a time.
One agent = one session = its own device (shell: `eval $(frostline session start)`); calls without `--device` go to it. It ends 2 min after the agent leaves (`--keep`). `up --from DEVICE` copies a stopped device's login.
In JSON output, read `ok`, `error` and `next`.
Screen space is points, 402x874, origin top-left. Durations are app time (`frostline help time`).
`frostline help --json` is the whole CLI (verbs, options, examples, exit codes) in one object; `frostline help VERB` is one verb.

## Code mode

Drive the device with MCP `execute` or `frostline run script.ts`. Use `search` or read `frostline://run/fl.d.ts` for operations.

Keep files with `d.screenshot({path: "out/shot.png"})` or `d.snapshot()`. Use the returned artifact ID with
`d.artifacts.read(id, {range: {offset: 0, length: 65536}})` and follow `next` until it is null. Use `d.artifacts.list()`
for files from earlier runs. The CLI equivalents are `frostline artifacts list` and `frostline artifacts read ID --offset 0 --length 65536`.
In MCP, read `frostline://artifacts` to list files.

### Keep a check

A check is a `.ts` file on your machine. Run that file (its text is sent, up to 64 KiB), not a copy. It passes when every
`d.*` call succeeds and nothing throws, from the app that is up: `d.wait({label: "Signed in", timeout: 20})` fails on a timeout.
Run: MCP `execute({file: "/work/checks/x.ts"})` or `frostline run checks/x.ts`; CI runs it after `frostline up App`.
A Maestro `.yaml` runs the same way; its first lines are `appId: BUNDLE` and `---` (`flow-header-missing` names them).

`d.verb("forward")` lists forwards. Pass `{pos: ["address"]}` for the device address. The laptop owns tunnel changes.
Run `frostline --device DEVICE forward 8081` on the laptop to create a tunnel or `frostline --device DEVICE forward rm 8081` to remove it.

## The loop

Change code, get it on the device, reach the screen, act, check, repeat. Make each repeated part one call, not four model turns:

```sh
frostline dev                                           # from a fresh session: app running, services up, on the screen you work on (`project status` says what exists)
frostline recipe NAME                                   # reach a screen with a recipe kept in the repository (`recipe list`)
frostline type "hello" --into "Message" --submit        # tap the field unless it has focus, type, press return; a password field is "<secure field>"
frostline tap-label "Open" --expect-visible "Details"   # act and check in one call; exit 16 says what is on screen instead
frostline look --diff --json                             # changed region since your last look, inline at 1x
frostline svc up backend --port auto --ready http://127.0.0.1:${PORT}/health -- ./run-backend.sh   # detached, as you; `job run NAME -- CMD` to its end; down stops them
```

A recipe is a Maestro flow, `.frostline/recipes/NAME.yaml` in the app's repository: first line `# what it does`, an assert of the screen
it reaches as the last step, `${NAME}` for values (secrets: `--env-file`, mode 600). `.frostline/project.yaml` names `app:` and
`default_recipe:`. `help loop` prints the rest, with an example file.

## 1. The first hour

```sh
frostline doctor --host --json                 # 1 install check: machine, runtime, host tools; fix what `next` says
frostline add MyApp.app                        # 2 add: once per build (.app, .zip or .tar.gz)
frostline up MyApp --minutes 60 --json         # 3 up: returns at the first screen, "state": "ready"
frostline look --json                          # 4 drive: labels, roles, frames and verdict
frostline tap-label "Sign in" --wait 5 --expect-visible "Welcome" --step sign-in
frostline wait-for "Loading" --gone --timeout 20        # 5 check: wait on a condition, never on a clock
frostline expect --visible "Welcome" --step signed-in   #   exit 16 with a screenshot and the tree if it did not happen
frostline stats --seconds 5 --json             #   one measured window: frame rate, memory, CPU
frostline record /tmp/take --seconds 5 --video --min-frames 1 # 6 record: frames, times and video.mkv (also of a still screen)
frostline down --all --wait                    # 7 clean up: every device of yours, and proof that nothing is left
frostline run show --json                      #   afterwards: what the run was and how it ended
```

The same path from the tool itself: `frostline help first-hour` (add `--json` for code-mode examples).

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

- Success has `state: ready` and `ok: true`. A failed first screen keeps the session for `frostline doctor` and `frostline ui-tree`. For `ready_by: system-alert`, see `ready_reason`.
- First launch can take a minute. Read stderr or `status` for progress. Use `frostline wait --for cache-ready --timeout 1800` for the shared cache. `add --no-warm` skips the warm launch.
- Sessions end after 23 min by default; `--minutes N` takes any whole number from 1 to 1440 (4.37.5). Check `remaining_s` in `status`.
- `error: busy` = an app is already up on this device: `frostline down`, or use another device (`frostline devices` lists them).
- Services and jobs belong to their device. A `shared: true` service starts once, stops with its last device; `svc down --every-device` stops yours.
- `error: full` (exit 4) = no room for another device. It lists who holds each device (`holders`) and what to do (`next`).
- Relaunch in place with `frostline relaunch`. For new builds, use `up MyApp --dev` and `frostline relaunch --app ./MyApp.app`.
- Stop: `frostline down` (1-2 s). End of a job: `frostline down --all --wait` stops every device of yours and reports anything left (4.37.6).

## 3. See the screen (text first)

| When | Code mode | CLI |
| --- | --- | --- |
| Read labels, roles, frames and verdict | `d.look()` | `frostline look --json` |
| See the entire screen at 1x, about 470 Claude tokens | `d.look({image:true})` | `frostline look --image --json` |
| Check a font, icon or 1-pixel border at 3x | `d.look({zoom:"Continue"})` | `frostline look --zoom Continue --json` |
| See only the region that changed since the last look | `d.look({diff:true})` | `frostline look --diff --json` |
| See a region move, up to ~1,500 tokens | `d.watch({target, during})` | `frostline watch --element Card --during steps.json` |
| Files to keep | `d.screenshot({path})` or `d.record({target})` | Retained PNG or cropped take. |

Natural image size costs about width × height / 750 Claude tokens. A full 3x shot is about 4,200 tokens before client downscaling. An MCP execute attaches up to three images. Sparse trees, alerts and failed expectations can attach a 1x image automatically.

Use `frostline find LABEL` to locate a label and `frostline ocr --json` for drawn text.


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

Use `frostline watch --element "Card" --during steps.json` to see one region move. The JSON plan is a list of `{name,args}` verb calls.
Keep the frames with `frostline record /tmp/take --element "Card"` or `--rect x,y,w,h` for a fixed crop. See `frostline help record` for video and timing options.

## 6. Limits you must know

- Drawing is on the CPU. Use `--time-scale` for animation work. See the installed `ALPHA-KNOWN-ISSUES.md` for device capacity and rendering limits.

## 7. More, by topic

`frostline help TOPIC`: `check` (is the machine ready), `trouble` (when something goes wrong), `record` (every flag and the recipe), `motion`, `test` (XCTest and XCUITest), `update`, `mcp`, `view` (the live page), `shared` (a team box), `releases` (which release added what).
UI tests: `help test` first (the XCTest prerequisites). `--time-scale N` is set at `up` only; a take of A app seconds costs A x N host seconds.
App and input paths are on the Linux machine. Pass launch secrets through a mode-0600 file with `frostline up --secrets FILE --secret-env VAR=NAME`. Keep secret values out of tool arguments. Flow secrets are redacted from text and reports; screenshots and videos can still show secret pixels.

<!-- cli -->
Examples: `frostline status`, `frostline tap 200 400`, `frostline up "Ice Cubes"`.
<!-- /cli -->
