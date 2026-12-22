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

Both ways run at every count on each side, and the table takes the faster one.

## The ladder

At 1, 2, 3, 4, 5, 6, 8, 10 and more devices, each with the app open:

1. New devices start. The bench waits until the runner's CPU use stops changing (at most 2 minutes).
2. The runner is read for 20 seconds with every device idle.
3. Every device taps without a pause for 45 seconds, all at once, once for each way of tapping.

It stops when the tool refuses another device, when more than 5% of the taps at a count fail, or after an hour. The result says which.

Frostline has a second limit that is not about devices: how many files it unpacks at once for one account (`no room to unpack
the archive`). The bench adds the app once and starts devices by its name, one after another. If that refusal still comes, the
result keeps its exact words under `workarounds`, the start is tried again, and it never counts as the device limit.

| Number | What it is |
|---|---|
| Busy devices with no failed tap | the last count before the first failed tap |
| p50, p95 | nearest rank over the verified taps; failed taps are counted beside them, not in them |
| Verified taps a second | verified taps that ended inside the 45 seconds, all devices together |
| Memory a device | (runner memory in use, less the fresh runner's before any install) / devices. In use is total less available, so file cache that can be dropped is not in it, and what devices share is counted once |
| CPU a device | (busy cores, less those with no device up) / devices |
| Job start to first verified tap | from the start of the runner's worker process, everything downloaded and nothing cached |

## How x86Sim is set up

With [its own CI script](https://github.com/x86sim/x86sim/blob/v0.18.0/docs/CI.md) (`install`, `prepare`, `boot`), then tuned
as its docs advise for many devices on one host:

- the `lean` feature set, which its docs mean for headless test pools
- every device a copy of one saved state that has the app in it, and the app's code translated ahead of time
- swap on zram only, half of RAM, and KSM on
- free devices left running, not frozen, because every device here is in use

The script runs from a checkout and not through `uses: x86sim/x86sim@...`, because a hosted runner stopped while unpacking the
repository as an action (v0.18.0, 2026-12-22):

```text
Could not find file '/home/runner/work/_actions/_temp_d02f6c86-8b31-4529-9705-13c1e728bb48/_staging/x86sim-629d26c87fa292bdafedea2974c3fece9ad1e837/cli/x86sim'.
```

The steps are the ones the action runs, so this changes how they start and nothing that is measured.

## What this does not say

- The two run different iOS versions: Frostline 26.5, x86Sim 27.2, each its default.
- The CPUs differ, and GitHub does not promise which one a job gets. Each result names it.
- One small app and one kind of tap. A heavy app costs more on both sides.
- Two other numbers would need another bench: how close the pixels are to a Mac's, and how much of iOS works.
