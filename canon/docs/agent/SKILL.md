---
name: frostline
description: Use when running an arm64 iOS simulator build on arm64 Linux with Frostline, driving or checking its UI, inspecting animation frames, running XCTest or XCUITest, or diagnosing and reporting a failed run.
---

# Frostline

## The model

Your MCP session has its own device: `execute` and, on the box, your shell's commands go there when they name none. Another is `device` in `execute`, the name of a device you started, in the shell too (`--device NAME`). With no session, `export FROSTLINE_DEVICE=NAME` once. In a script `d` is that device; `d.on("b")` (or `d.on({name: "b"})`) is another of yours, same API (a new name: `d.on("b", {create: true})`), `.up("App")` starts it, `.down()` stops it, and `fl.each(["a", "b"], (d) => ...)` drives several side by side. On a team box device names are yours alone (only you see, drive or stop them); slot caps (default 6/member, 24/box) cap how many run (`busy`/`full`). Address the screen in points from the top-left. Durations are app time unless marked wall time. Read `ok`, then `error` and `next` on failure.

## Code mode first

Use MCP `execute` (on the box also `frostline run check.ts`) for anything with more than one step: a script calls typed, synchronous `d.*` methods. Find them with MCP `search` or `search("deep link")` in a script (MCP resource `frostline://run/fl.d.ts` has them all).
- **Lifecycle and input:** `d.up` (`{deviceType: "ipad-a16"}` for iPad), `d.status`, `d.relaunch`, `d.down`; `d.look` reads the screen (`{image: true}` adds a 1x picture, 3x with `scale: "native"`, `{zoom}` a 3x crop; first 3 shown inline, `image_path` is the file; CLI `look --out PATH`; `labels` are visible `{label, role, x, y}`; `{allLabels: true}` lifts the 50 cap, `{raw: true}` lists all; `only` adds `rows` with refs); `d.tap`, `d.type`, `d.swipe`, `d.gesture` (pinch, rotate, fingers), `d.key`.
- **Events:** `d.when("alert", e => e.tap("Allow"))`, also `"screen"`, `"log"`, `"crash"`: handlers run between calls; an alert-blocked wait reruns.
- **Clock and timeout:** `Date.now()` follows `run_elapsed_ms` (app time since the run started) and moves between calls. A script stops after 300 s of wall time by default; raise it with `--timeout N` (`frostline run`) or `timeout` (MCP `execute`), up to 600.
- **Type check:** a wrong method, option or name anywhere runs nothing (`// @ts-nocheck` skips).
- **Failures:** a failed call throws a `FrostlineError` with `code`, `message`, `call`, `reply`, `next` (a command), `or`, `hint` and the evidence (`first_unmet`, `screen`). Catch `not-found`, `expectation`, `busy`, `no-effect`, `unsupported`, refusals and a verb's timeout, and go on: `try { d.tap("Skip") } catch (e) { if (e.code !== "not-found") throw e }`. A lost reply, a broken device, the run deadline or 2000 calls end the run; later calls throw `run-stopped`. Bad arguments: `TypeError` with the accepted shape.
- **Expectations:** an unmet `d.expect` (or the `{expect: ...}` option) throws code `expectation` whose message names what was expected, the closest label on screen and the screen (`e.first_unmet`, `e.screen.labels`).
- **Settling:** an action returns at its first effect; the next look or action waits for the screen to settle. `d.tap`, `d.type`, `d.swipe`, `d.key` answer `settled: false`, `first_effect_ms`; the next call carries it as `previous_input` (`effect.navigated`, `effect.covered`). `{settle: true}` (CLI `--settle`) waits and returns `effect`; `{expect}` checks in the call.
- **Typing:** `d.type` goes key by key only for a-z, 0-9, space and `-`; other text in one step. Masked fields (passwords, e-mail): `via: "hid"`. A keyboard extension: `frostline device keyboard add ID`, the globe `Next keyboard`; another app's: `relaunch --app` it first (`up --dev`).
- **Recording:** `d.record({target?, layers?, analyze?, keep?, during})` returns `presented`, `missed`, `moved`, fits (5 elements, 2 s), `artifact` if keep; CLI `record DIR --layers`, `record analyze DIR`.
- **Namespaces:** `d.frame` (freeze, step, stats; animations need no freeze), `d.net` (fake, calls, clear, probe, status), `d.state` (app data), `d.device` (faceId, conditions, rotation, appearance, URLs), `d.test` (XCTest, flows), `d.artifacts`, `d.app` (list, remove), `d.run` (your session's last run only), `d.report()`.
- **CLI only:** `artifacts save`. **MCP tools on a laptop login, run there:** `app`, `rn`, `net`.
- **Laptop login:** `run` and host/admin commands (plus `artifacts` and box-only help topics) are box-only; use `execute` or ssh (`frostline help` lists laptop commands).

To wait for anything, use d.wait. There are no timers: each d.* call blocks until the device answers, so a script runs top to bottom. `setTimeout` throws. A script call is the CLI path camelCased (`device open-url URL` is `d.device.openUrl(URL)`, `state push` is `d.state.push`); an option `fooBar` is `--foo-bar` (`source: "native"` is `--source native`), `expect: {visible}` is `--expect-visible`, and the one required string is the CLI's first positional. Two need more:

- `d.wait`: `d.wait("Home")`, `d.wait({label: "Spinner", gone: true})`, `d.wait({still: true})`, `d.wait({ms: 500})` (app time; refused past the run's end), `d.wait(() => cond, {timeout, every})` for a condition you compute (`.value`: first truthy result; timeout error's `last`: final one), `d.wait({for: "quiet"})` (a box condition).
- `key back` (`d.key("back")`) presses the nav bar's back button, else the edge swipe; `d.key("escape")` closes a sheet.
Shell one-offs: `frostline help VERB`; a good `up`, `status` or `down` you type answers in short, `--verbose` in full; box guides `frostline help TOPIC`, code-mode examples `frostline help first-hour`.

<!-- cli -->
Examples: `frostline status`, `frostline tap "Settings"`, `frostline up "Ice Cubes"`.
<!-- /cli -->

## The loop

1. Add each build (`frostline app add PATH`, MCP: `app`), `frostline down` if a device is up, `frostline up APP`.
2. Reach the screen with a flow (`frostline test flow PATH`) or a script. Save paths as Maestro YAML, ending in an assertion (`frostline help loop`).
3. Act and check in one call: `d.tap("Open", {expect: {visible: "Details"}})`.
4. See what changed: `d.look({diff: true})`.
5. What else changed: `frostline review OLD NEW --flow FILE --meant "Open"` (`review.flow` in a script). Mend surprises or report them.

```sh
frostline tap "Open" --expect-visible "Details"
```

## A saved check

Keep checks as `.ts` files in the repo; run them with MCP `execute({file: PATH})`, or in CI with `frostline run checks/sign-in.ts`. The app is up; end in an assertion:

```ts
// checks/sign-in.ts
d.relaunch(); // {clearState: true} if the app keeps its login
const t0 = Date.now();
d.tap("Phone number");
d.type("2125550142", {via: "text"});
d.key("return");
const code = d.wait(() => d.look().labels?.find((l) => /code/i.test(l.label)) ?? null, {timeout: 20});
console.log("code screen after", Date.now() - t0, "ms");
d.expect({visible: code.value.label, gone: "Phone number", timeout: 15});
```

Teammate and laptop setup: `frostline help team`.

## Hand it over

Built or started something the person will want to see? Leave its device up (one started with `--device NAME` outlives your session) and end with its link. In your shell on the box:

```sh
frostline --device NAME view --keep --json
```

It starts the page only when none runs, and changes nothing of one that does. Your last words: `url` whole, and who can open it, as `opens` says. If there is a `wider`, that command makes a link for their phone; the choice is theirs. The link drives every device of the account: give it to your person alone, never into a file, a commit or a pull request. Refused, or no shell on the box: tell them to run `frostline view` there.

## State, network, React Native

Stop the app before `frostline state save NAME --app APP` or `state restore NAME` (`d.state.save`, `d.state.restore`); restore before launch to skip login. `d.fork()` (`frostline --device A fork B`) starts B with A's app data of now. Photos, contacts and files go in with `frostline state push` (`frostline help media`).
React Native cells often have no label of their own: tap by point, `d.tap(x, y)`. For a cell's frame, take a labelled text inside it (`labels[i].frame` of `d.look()` is `[x, y, w, h]` in points), read it off `d.look({image: true})` (one pixel is one point), or find the view in `frostline look --raw --json` (`cls`, frame `f`). App text often has no-break spaces: match with `contains` or a regex.
In an Expo project, plain `frostline rn up` opens it in Expo Go, with no build.
For a development build, `frostline rn up MyApp --port 8081 --forward 3000 --wait-for Home` where Metro runs, or with no shell the MCP tool `rn({action: "up", app: "MyApp", port: 8081, forward: [3000], waitFor: "Home"})`. `--forward` ports are backends on your machine; `frostline net status` (`d.net.status()`) gives the address the app uses for them (read it before you start Metro). Start Metro first. Forwards stay until `rn down`.
Any other backend: `net forward PORT` (MCP `net({action: "forward", port: 3000})`; `--end` / `end: true` stops it); probe via `d.net.probe`. Mock/inspect HTTP via `d.net.fake({url, status, json, delay, fail})`, `d.net.calls()`, `d.net.clear()`; Face ID: `d.device.faceId("enroll" | "match" | "no-match")`.

## When something breaks

`frostline autopsy` summarizes a failure, `frostline logs` has detail (React Native's `console.log`: `d.logs().console`), `frostline doctor` checks launch and host. File a bug with `frostline report --out /tmp` and the steps.
A device's host CPU and memory are in its unit, `unit` in `frostline status --json`.
