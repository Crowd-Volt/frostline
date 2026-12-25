# Runner bench

How many busy iPhones fit on one free GitHub runner, and how fast is a verified tap? This answers it for two simulators
that run iOS apps on Linux, on the free runner each one needs:

- **Frostline** on `ubuntu-24.04-arm` (Arm64)
- **[x86Sim](https://github.com/x86sim/x86sim)** on `ubuntu-24.04` (x64), at both of its fidelities

GitHub gives public repositories both runners free, with 4 vCPU and 16 GB each
([its table](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)). Every job records what its runner
really had.

## Run it yourself

1. Fork this repository, open the fork's **Actions** tab and enable workflows.
2. Choose **runner-bench**, then **Run workflow**.

The table is on the run's page. No secret, account or machine of ours is involved: the workflow downloads the released kit,
the released x86Sim and the released sample app, checks each against a digest or a signature, and Apple's iOS runtime comes from Apple.

To check that a result file came from that workflow at that commit, download the `runner-bench-all` artifact and run:

```sh
gh attestation verify runner-bench-frostline-1.json --repo YOU/frostline
```

## The rule

The app is ParityLab, the sample app of the Frostline release, the same file on both sides. Its Landscape Hit screen has a
button, Leading Edge, that adds one to a line of text: `hits=L1|T0|B0`, then `hits=L2|T0|B0`.

A tap counts only when that exact text is then on screen, within 10 seconds on the runner's clock. A lost tap, a doubled tap
and a stale screen all fail. The time runs from sending the tap to knowing the text is there.

- **Frostline:** `frostline tap "Leading Edge" --expect-visible TEXT`, as a shell command (`cli`) and over its MCP server (`mcp`).
- **x86Sim:** its tap returns before anything is confirmed, so the text is checked after it, over its MCP server: with its own
  `expect` (`expect`), and by reading `snapshot` again and again (`poll`). Its tap is sent with `after: none`, which skips its
  wait for a still screen.

Both ways run at every count on each side, and the table takes the faster one. A way that fails more than 5% of its taps while the
other works is not tried at higher counts, and the report says which, where and why.

## The ladder

At 1, 2, 3, 4, 6, 8, 10 and more devices, each with the app open:

1. New devices start, one after another, once the runner is calm again. The bench then waits until the tool's own background
   work is over and the runner's CPU use stops changing (at most 2 minutes).
2. The runner is read for 20 seconds with every device idle.
3. With one device only: one tap a second for 40 seconds. No tap waits for the one before it, so this is how fast one tap is.
4. Every device taps without a pause for 45 seconds, all at once. A tap can then also wait for the screen to settle from the
   one before it.

It stops when the tool refuses another device or one does not boot, when more than 5% of the taps at a count fail, or after 150
minutes. The result says which. A device that does not boot in x86Sim's own 900 seconds is started once more. If only some of the new devices came up, that count is measured too.

Frostline has a second limit that is not about devices: how many files it unpacks at once for one account (`no room to unpack
the archive`). The bench adds the app once and starts devices by its name, one after another. If that refusal still comes, the
result keeps its exact words under `workarounds`, the start is tried again, and it never counts as the device limit.

| Number | What it is |
|---|---|
| Busy devices with no failed tap | the last count before the first failed tap or the first device that stopped answering |
| Devices out | devices on which the button, and then a reset of the screen, no longer worked. The result keeps what each one showed, and when it came back if it did |
| p50, p95 | nearest rank over the verified taps; failed taps are counted beside them, not in them |
| Verified taps a second | verified taps that ended inside the 45 seconds, all devices together |
| Memory a device | (runner memory in use, less the fresh runner's before any install) / devices. In use is total less available, so file cache that can be dropped is not in it, and what devices share is counted once |
| CPU a device, idle; CPU of one busy device | (busy cores, less those with no device up) / devices |
| CPU a verified tap | busy cores / verified taps a second, at the count with the most of them |
| Job start to first verified tap | from the start of the runner's worker process, everything downloaded and nothing cached |

## How x86Sim is set up

With [its own CI script](https://github.com/x86sim/x86sim/blob/v0.18.0/docs/CI.md) (`install`, `prepare`, `boot`), then tuned
as its docs advise for many devices on one host:

- the `lean` feature set, which its docs mean for headless test pools
- every device a copy of one saved state, and the app installed on each
- iOS's code translated ahead of time, as `prepare` does it. The app's code is not (`X86SIM_APP_AOT=0`): x86Sim's image had no
  room for it (`slab full, 1 chunks stay lazy`), and each install would write the whole image again
- swap on zram only, half of RAM, and KSM on
- free devices left running, not frozen, because every device here is in use
- its limit on the load average off (`x86sim limits set X86SIM_MAX_LOAD=0`). Its own preparation leaves the load over that limit,
  and it refused the first device: `load 13.3, a boot needs it under 8.0`. Its memory limit stays on

The script runs from a checkout and not through `uses: x86sim/x86sim@...`, because a hosted runner stopped while unpacking the
repository as an action (v0.18.0, 2026-12-22):

```text
Could not find file '/home/runner/work/_actions/_temp_d02f6c86-8b31-4529-9705-13c1e728bb48/_staging/x86sim-629d26c87fa292bdafedea2974c3fece9ad1e837/cli/x86sim'.
```

The steps are the ones the action runs, so this changes how they start and nothing that is measured.

## What this does not say

- The two run different iOS versions: Frostline 26.5, x86Sim 27.2, each its default.
- The CPUs differ, and GitHub does not promise which one a job gets. Each result names it. The x64 runners vary more: Intel and
  several AMD models came up.
- "No failed tap" is not "fast". Look at the time a tap takes at each count too: a full runner answers in seconds, not
  milliseconds.
- Each device sends its next tap when the last one is verified, so a slow runner is also sent fewer taps.
- Nothing is cached on either side. x86Sim's docs advise keeping its translated code and a booted device in the Actions cache,
  which would shorten its start. Its iOS runtime, about 30 GB unpacked, is over GitHub's default cache size.
- Frostline waits for the screen to settle before each tap. x86Sim's own wait for that is switched off here (`after: none`).
- One small app and one kind of tap. A heavy app costs more on both sides.
- Two other numbers would need another bench: how close the pixels are to a Mac's, and how much of iOS works.
