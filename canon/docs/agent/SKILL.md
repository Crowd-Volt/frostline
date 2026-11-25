---
name: frostline
description: Use when running an arm64 iOS simulator build on arm64 Linux with Frostline, driving or checking its UI, inspecting animation frames, running XCTest or XCUITest, or diagnosing and reporting a failed run.
---

# Frostline

## The model

Use one agent session and its own device. In a shell, start it with `eval "$(frostline session start)"`.
Address the screen in points from the top-left. Read durations as app time unless marked as wall time.
Read `ok`, then `error` and `next` on failure.

## Prefer code mode

Use MCP `execute` or `frostline run checks/example.ts` for multi-step work. In a saved check, the app under test is already running. Leave its lifecycle to the caller and omit `d.up`, `d.down`, and `d.relaunch`.
Use typed `d.*` methods for lifecycle (`d.up`, `d.status`, `d.relaunch`, `d.down`), screen reads (`d.look`), input (`d.tap`, `d.type`, `d.swipe`, `d.key`), and conditions (`d.wait`, `d.expect`).
Find signatures through MCP `search`, script `search()`, or `fl.d.ts` (MCP resource `frostline://run/fl.d.ts`). In code mode a failed call throws a `FrostlineError` (`code`, `reply`): catch not-found, an unmet expectation, busy and refusals and the run goes on; a lost reply, a broken device, the call limit or the deadline end it. `fl.d.ts` has the failure rules, the clock (`Date.now()` follows `run_elapsed_ms`), `d.watch` shapes and `fl.tap_and_diff` settling. A script stops at 60 s (`--timeout N`, or `timeout` for `execute`, up to 600). `d.type` types key by key (about 13 s a call, ASCII only, exact for masked fields); `via: "text"` takes about 0.9 s and is exact for emoji and accents.
Explore `d.frame` for frame stepping, `d.motion` for motion analysis, `d.net` for backend probes, `d.state` for app data, `d.device` for device settings, and `d.test` for test runners.

Use the CLI for one-off shell calls. Save a whole file from its artifact ID with `frostline artifacts save ID ~/takes/t1.mp4`. Run `frostline help VERB` for options, `frostline help TOPIC` for guides, or `frostline help first-hour` for the setup walkthrough and code-mode examples.

<!-- cli -->
Examples: `frostline status`, `frostline tap 200 400`, `frostline up "Ice Cubes"`.
<!-- /cli -->

## The loop

1. Build on your machine or a build service. Select the box with the remote client’s `context use NAME`, upload with `frostline add PATH`, and launch with `frostline up APP`.
2. Reach the target screen with `frostline flow PATH` using a flow from your checkout.
3. Act and check in one call, for example `d.tap("Open", {expect: {visible: "Details"}})`.
4. Inspect what changed with `d.look({diff: true})` or inspect the current screen with `frostline look`. Repeat from the screen you now see.

```sh
frostline tap-label "Open" --expect-visible "Details"
```

## Flows

Save repeatable paths as Maestro YAML in your checkout and end them with an assertion. Run `frostline flow FILE` from the local client. See `frostline help loop` for an example.

## State

Stop the app before saving or restoring its data. Use `frostline snapshot save NAME APP` and `frostline snapshot restore NAME`, or `d.state.save` and `d.state.restore`.
Restore the saved app data before launch to skip login and setup. Every launch starts a new process.
Use `frostline up APP --from DEVICE` to seed an empty app-data store from another stopped device you own.

## Network

For React Native and Expo development builds, run `frostline rn up MyApp --port 8081 --wait-for Home` on the Metro machine. Use your app's ready label and leave the command running. Use a normal SSH context from a laptop. If your key uses a forced command, run Metro and the command on the box in a direct member shell. The Go client will remove this limitation with HTTPS forwarding.

Start backends on your machine or CI runner. With your device context selected, run the client’s `forward allow localhost:8081` once, then `frostline forward 8081`. Substitute your service’s port. Use `frostline forward address` for the device-visible address.
Check an observed URL from the device with `frostline net probe URL` or `d.net.probe`. Run builds locally or on a build service, then upload the app with `frostline add PATH`.
Network tape record and replay are unavailable on current kits.

## Animations

Use `d.watch` for a quick check of a region while an action runs.
On CPU boxes, use `d.frame.freeze`, `d.frame.step`, and `d.frame.resume` for exact frames; they need a device started with `frostline up APP --variant framestep` and answer `unsupported` (with that `next`) otherwise. Real-time recordings can drop frames.

## When something breaks

Run `frostline autopsy` for a failure summary, `frostline logs` for detail, and `frostline doctor` for launch or host diagnostics.
To file a bug, create a scrubbed bundle with `frostline report --out /tmp` and include its path with the reproduction steps.

## Rules of thumb

- Wait on conditions with `d.wait`. Skip fixed sleeps.
- Give each action one check for the outcome you need.
- Keep repeatable checks as `.ts` files in the repo and run those files in CI.
