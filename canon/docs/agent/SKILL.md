---
name: frostline
description: Use when running an arm64 iOS simulator build on arm64 Linux with Frostline, driving or checking its UI, inspecting animation frames, running XCTest or XCUITest, or diagnosing and reporting a failed run.
---

# Frostline

## The model

Use your own device. In a shell, `export FROSTLINE_DEVICE=NAME` once or pass `--device NAME`; over MCP every tool takes `device`. In a script `d` is that device and `d.on("b")` is another of yours with the same API: `d.on("b").up("App")` starts it, `.down()` stops it (CLI: `frostline --device b up App`). On a team box your device names are yours alone (two members' `b` never meet), only you can see, drive or stop them, and a cap (3 by default) limits how many run at once: "device cap reached (N)". Address the screen in points from the top-left. Durations are app time unless marked as wall time. Read `ok`, then `error` and `next` on failure.

## Code mode first

Use MCP `execute` (or `frostline run check.ts`) for anything with more than one step: a script calls typed `d.*` methods and every call finishes synchronously. Find signatures with MCP `search`, `search("query")` in a script, or `fl.d.ts` (MCP resource `frostline://run/fl.d.ts`). In a saved check the app is already running: omit `d.up`, `d.down` and `d.relaunch`.
- **Lifecycle and input:** `d.up`, `d.status`, `d.relaunch`, `d.down`; `d.look` reads the screen (`{image: true}` attaches a picture over MCP; `labels` in the reply are what a person sees, once each, as `{label, role, x, y}`; views covered by a sheet or another view (text drawn outside its parent's edges reads covered too), keyboard keys and id-only text are left out and counted in `nodes_hidden`, and `{raw: true}` lists them; with `only`, `rows` with refs join `labels`; what a script returns is cut to `out_tokens`, so return what you need); `d.tap`, `d.type`, `d.swipe`, `d.key`. Act and check in one call: `d.tap("Log in", {expect: {visible: "Home"}})`.
- **Clock and timeout:** `Date.now()` follows `run_elapsed_ms` (app time since the run started) and moves between calls. A script stops after 300 s of wall time by default; raise it with `--timeout N` (`frostline run`) or `timeout` (MCP `execute`), up to 600. The run then fails with error `timeout`, and the message names the timeout it had and how to raise it.
- **Failures:** a failed call throws a `FrostlineError` with `code`, `message`, `call`, `reply` and the evidence (`next`, `first_unmet`, `screen`). Catch `not-found`, `expectation`, `busy`, `no-effect`, `unsupported`, refusals and a verb's own timeout, and the run goes on: `try { d.tap("Skip") } catch (e) { if (e.code !== "not-found") throw e }`. A lost reply, a broken device, the run deadline or 2000 calls end the run; later calls throw `run-stopped`. Bad arguments throw a `TypeError` that prints the accepted shape.
- **Expectations:** an unmet `d.expect` (or the `{expect: ...}` option) throws code `expectation` whose message names what was expected, the closest label on screen and the screen (`e.first_unmet`, `e.screen.labels`).
- **Typing:** `d.type` types key by key (about 13 s a call, ASCII, exact for masked fields); `via: "text"` takes about 0.9 s and handles emoji and accents.
- **Namespaces:** `d.watch({target, during})` checks a region while an action runs; `d.motion` (motion capture and analysis), `d.frame` (exact frames where frame stepping is on: off by default, else `unsupported` with why and a `next`; real-time recordings can drop frames), `d.net.probe`, `d.state` (app data), `d.device` (rotation, appearance, URLs), `d.test` (XCTest, flows, artifacts).
- **CLI only:** `frostline add` (upload a build), `frostline rn up`, `frostline forward`, `frostline record`, `frostline artifacts save`, `frostline report`.

To wait for anything, use d.wait. There are no timers: each d.* call blocks until the device answers, so a script runs top to bottom.

| Wait for | Call |
|---|---|
| a label, or its disappearance | `d.wait("Home")`, `d.wait({label: "Spinner", gone: true, timeout: 20})` |
| a still screen | `d.wait({still: true})` |
| a condition you compute | `d.wait(() => cond, {timeout, every})`: seconds; `.value` is the first truthy result, the timeout error's `last` the final one |
| a fixed pause (last resort) | `d.wait({ms: 500})`: app time; refused at once if it would outlast the run |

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

## Teammate setup

For an agent the working route is MCP over ssh, which acts as you on your own device with every tool: `claude mcp add frostline -- ssh you@BOX frostline mcp`. On the box itself, `frostline skill --install`. A laptop can also drive the box with its own `frostline`, no ssh: your admin runs `sudo frostline team add NAME` on the team box (a box installed with `--team`; `team invite NAME` makes a fresh invite), which switches on your serve and prints an invite (`flinv3:...`) and one install line. Run that line on your laptop: it installs the front, checks it against the box's key and logs in, so there is no separate login step. Then every command (`frostline up App`, `frostline look`) runs from the laptop with your own token, and `frostline context ls` lists your boxes. From the laptop, `frostline help` lists the verbs that run from there (`help VERB` for flags); among them, the version verb shows the laptop's front and the box's build, and the ps verb lists your own devices. Anything else is box-only and is refused with the reason and the ssh form; so are help topics such as `help media`.

### Known limits (0.1 preview): through a laptop context, not over ssh
- MCP `execute`, `search` and the screenshot work through a context in this release, for your own devices (a box on an older kit refuses them: use the ssh line above). Code Mode is on by default, so `execute` works; an admin can turn it off with `--no-code-mode` at install or `echo off | sudo tee /etc/frostline/run`.
- `frostline forward --device lap1` (an alias) and the front's self-update work in this release; a box on an older kit refuses the alias, and an older kit's update would not follow a context.
- The invite's token drives MCP for your own devices. For one device only, make a pinned token on the box (`frostline token create --name N --scope drive --device D`) and log in with it under its own name: `frostline login URL --pin PIN --core-key FP --name BOX-agent --token-file FILE` (URL and PIN: `frostline context ls --json`; FP: the 64 hex digits after the pin in the invite). Always pass `--name`, or the login replaces the invite's. `frostline mcp install --client claude --device NAME` registers the laptop's MCP server and installs this skill.

## State, network, React Native

Stop the app before `frostline snapshot save NAME APP` or `snapshot restore NAME` (`d.state.save`, `d.state.restore`); restore saved data before launch to skip login. `frostline up APP --from DEVICE` seeds app data from another stopped device you own. Photos, videos, contacts and other files go in with `frostline push-file` (`frostline help media`).
For a React Native or Expo dev build run `frostline rn up MyApp --port 8081 --wait-for Home` where Metro runs (add `--forward PORT` for each local backend, and `forward address` before you start Metro to learn the URL the app uses for them). Frostline never starts Metro. It returns once the app is ready and keeps the forwards until `frostline rn down`; `--attach` stays in the foreground. A failed launch names its run folder (`frostline rn status` too).
Forward a local backend with `forward allow localhost:8081` once, then `frostline forward 8081`; `frostline forward address` gives the device-visible address. Probe a URL from the device with `frostline net probe URL` or `d.net.probe`.

## When something breaks

`frostline autopsy` summarizes a failure, `frostline logs` has detail, `frostline doctor` diagnoses launch and host problems. File a bug with `frostline report --out /tmp` and the reproduction steps.
Rules of thumb: wait on labels and conditions, not pauses; give each action one check; keep repeatable checks as `.ts` files in the repo and run them in CI.
