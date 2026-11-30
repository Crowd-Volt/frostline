---
name: frostline
description: Use when running an arm64 iOS simulator build on arm64 Linux with Frostline, driving or checking its UI, inspecting animation frames, running XCTest or XCUITest, or diagnosing and reporting a failed run.
---

# Frostline

## The model

Use your own device. In a shell, `export FROSTLINE_DEVICE=NAME` once or pass `--device NAME`. MCP `execute` takes `device`: the name of a device you started (`frostline --device NAME up APP`); left out, it is your session's own. In a script `d` is that device. `d.on("b")` (the same as `d.on({name: "b"})`) is another of yours with the same API and starts nothing by itself: `d.on("b").up("App")` starts it, `.down()` stops it. On a team box your device names are yours alone (two members' `b` never meet), only you can see, drive or stop them, and a cap (3 by default) limits how many run at once: "device cap reached (N)". Address the screen in points from the top-left. Durations are app time unless marked as wall time. Read `ok`, then `error` and `next` on failure.

## Code mode first

Use MCP `execute` (or `frostline run check.ts`) for anything with more than one step: a script calls typed `d.*` methods and every call finishes synchronously. Find them by what they do with MCP `search` or `search("deep link")` in a script (`fl.d.ts`, MCP resource `frostline://run/fl.d.ts`, has them all); a wrong name answers "did you mean". A method takes an options object; where one string is all it requires, that can come first: `d.key("return")`, `d.device.openUrl("app://x")`.
- **Lifecycle and input:** `d.up`, `d.status`, `d.relaunch`, `d.down`; `d.look` reads the screen (`{image: true}` attaches a picture over MCP; `labels` in the reply are what a person sees, once each, as `{label, role, x, y}`; views covered by a sheet or another view (text drawn outside its parent's edges reads covered too), keyboard keys, id-only text and repeats of a listed text are left out, counted in `nodes_hidden` and named in `labels_note`, `{allLabels: true}` lifts the limit of 50 and keeps that filter, and `{raw: true}` turns the filter off and lists everything; with `only`, `rows` with refs join `labels`); `d.tap`, `d.type`, `d.swipe`, `d.key`. Act and check in one call: `d.tap("Log in", {expect: {visible: "Home"}})`.
- **Clock and timeout:** `Date.now()` follows `run_elapsed_ms` (app time since the run started) and moves between calls. A script stops after 300 s of wall time by default; raise it with `--timeout N` (`frostline run`) or `timeout` (MCP `execute`), up to 600. The run then fails with error `timeout`, and the message names the timeout it had and how to raise it.
- **Failures:** a failed call throws a `FrostlineError` with `code`, `message`, `call`, `reply` and the evidence (`next`, `first_unmet`, `screen`). Catch `not-found`, `expectation`, `busy`, `no-effect`, `unsupported`, refusals and a verb's own timeout, and the run goes on: `try { d.tap("Skip") } catch (e) { if (e.code !== "not-found") throw e }`. A lost reply, a broken device, the run deadline or 2000 calls end the run; later calls throw `run-stopped`. Bad arguments throw a `TypeError` that prints the accepted shape.
- **Expectations:** an unmet `d.expect` (or the `{expect: ...}` option) throws code `expectation` whose message names what was expected, the closest label on screen and the screen (`e.first_unmet`, `e.screen.labels`).
- **Settling:** `d.tap`, `d.type`, `d.swipe`, `d.key` return once the input is delivered (`settled: false`); the next call on the device waits for the screen to settle and carries the effect as `previous_input` (`effect.navigated`, `effect.covered`). `{settle: true}` waits in the call and returns `effect`; `{expect}` checks in the call.
- **Typing:** `d.type` types key by key (about 13 s a call, ASCII, exact for masked fields); `via: "text"` takes about 0.9 s and handles emoji and accents.
- **Namespaces:** `d.watch({target, during})` checks a region while an action runs; `d.motion` (motion capture and analysis), `d.frame` (exact frames where frame stepping is on: off by default, else `unsupported` with why and a `next`; real-time recordings can drop frames), `d.net.probe`, `d.state` (app data), `d.device` (rotation, appearance, URLs), `d.test` (XCTest, flows, artifacts).
- **CLI only:** `frostline add`, `record`, `artifacts save`, `report`. **MCP tools, run on your machine:** `rn`, `forward`.

To wait for anything, use d.wait. There are no timers: each d.* call blocks until the device answers, so a script runs top to bottom. CLI verbs and script calls do not all share a name:

| Shell (after `frostline`) | Script |
|---|---|
| `tap-label "Save"`, `tap 200 400` | `d.tap("Save")`, `d.tap(200, 400)` |
| `back` | `d.tap("Go back")` (or `"Back"`); close a sheet with `d.key("escape")` |
| `wait-for "Home"`, `wait-for "Spinner" --gone` | `d.wait("Home")`, `d.wait({label: "Spinner", gone: true, timeout: 20})` |
| `wait-stable` | `d.wait({still: true})` |
| (none: a condition you compute) | `d.wait(() => cond, {timeout, every})`: seconds; `.value` is the first truthy result, the timeout error's `last` the final one |
| (last resort: a fixed pause) | `d.wait({ms: 500})`: app time; refused at once if it would outlast the run |
| `look`, `screenshot` | `d.look()`, `d.look({image: true})` |
| `open-url URL` | `d.device.openUrl(URL)` |
| `expect --visible "Home"` | `d.expect({visible: "Home"})` |

`setTimeout` and `setInterval` throw with the `d.wait` call to use instead.
Use the CLI for one-off shell calls: `frostline help VERB` for options, `frostline help TOPIC` for guides, `frostline help first-hour` for setup and code-mode examples.

<!-- cli -->
Examples: `frostline status`, `frostline tap 200 400`, `frostline up "Ice Cubes"`.
<!-- /cli -->

## The loop

1. Build on your machine or a build service, upload with `frostline add PATH`, and launch with `frostline up APP`.
2. Reach the target screen with a flow (`frostline flow PATH`) or a script. Save repeatable paths as Maestro YAML in your checkout, ending in an assertion (`frostline help loop` has an example).
3. Act and check in one call, for example `d.tap("Open", {expect: {visible: "Details"}})`.
4. Inspect what changed with `d.look({diff: true})`, or read the current screen with `frostline look`. Repeat from the screen you now see.

```sh
frostline tap-label "Open" --expect-visible "Details"
```

## A saved check

Keep repeatable checks as `.ts` files in the repo and run them in CI (`frostline run checks/sign-in.ts`, or MCP `execute({file: PATH})`). The app is already running, and the check ends in an assertion:

```ts
// checks/sign-in.ts: starts on the phone number screen.
const t0 = Date.now();
d.tap("Phone number");
d.type("2125550142", {via: "text"});
d.key("return");
const code = d.wait(() => d.look().labels?.find((l) => /code/i.test(l.label)) ?? null, {timeout: 20});
console.log("code screen after", Date.now() - t0, "ms");
d.expect({visible: code.value.label, gone: "Phone number", timeout: 15});
```

A teammate, a laptop without ssh, and what a laptop context does not carry yet: `frostline help team`.

## State, network, React Native

Stop the app before `frostline snapshot save NAME APP` or `snapshot restore NAME` (`d.state.save`, `d.state.restore`); restore saved data before launch to skip login. `frostline up APP --from DEVICE` seeds app data from another stopped device you own. Photos, videos, contacts and other files go in with `frostline push-file` (`frostline help media`).
React Native cells often have no label of their own: tap them by point, `d.tap(x, y)`. For a cell's frame, take a labelled text inside it (`labels[i].frame` of `d.look()` is `[x, y, w, h]` in points), read it off `d.look({image: true})` (one pixel is one point), or find the view in `frostline ui-tree --all --json` (`cls`, frame `f`). App text often has no-break spaces: match it with `contains` or a regex.
For a React Native or Expo dev build, run `frostline rn up MyApp --port 8081 --forward 3000 --wait-for Home` where Metro runs, or with no shell call the MCP tool `rn({action: "up", app: "MyApp", port: 8081, forward: [3000], waitFor: "Home"})`. `--forward` ports are backends on your machine; `frostline forward address` (`d.forward.address()`) gives the URL the app uses for them (read it before you start Metro). Frostline never starts Metro. It returns once the app is ready and keeps the forwards until `rn down` (`rn status` and a failed launch's run folder help).
Any other backend: `forward allow localhost:8081` once, then `forward 8081` (MCP: `forward({action: "allow", target: "localhost:8081"})`, then `forward({action: "start", port: 8081})`). Probe a URL from the device with `frostline net probe URL` or `d.net.probe`.

## When something breaks

`frostline autopsy` summarizes a failure, `frostline logs` has detail, `frostline doctor` diagnoses launch and host problems. File a bug with `frostline report --out /tmp` and the reproduction steps.
Rules of thumb: wait on labels and conditions, not pauses; give each action one check.
