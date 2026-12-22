# ParityLab: Frostline against Apple's Simulator

ParityLab is a small fixture app (`app/`, bundle `dev.frostline.parity.lab`). Each of its screens, a *probe*, exercises one part of
iOS and publishes a receipt: one accessibility element, `parity.<name>.receipt`, whose label is JSON saying what the app saw
(frames, counters, delegate calls, errors). The same steps ran on Apple's Simulator on a Mac, three times. The check runs them
on a Frostline device and compares the values.

## The pull request check

`.github/workflows/paritylab.yml` runs on a GitHub arm64 runner when a pull request touches the runtime, the launcher or Go code:

1. it installs the release kit named in the workflow (the repository's own action, the kit from the actions cache);
2. `canon/ci/action/pr_kit.py` puts the pull request's scripts and Go binaries into that kit;
3. `gate.py check` boots one device, runs the gated probes with `run_device.py` and compares them with `oracle/`;
4. `pr_kit.py report` lists every changed file the device did not run.

**The base commit judges.** The gate, the floor, the steps, the recordings and the job's scripts are taken from the commit the pull
request merges into. When a pull request changes one of them, the job "Changes to the check itself, accepted by a person" is red
and prints a line, `accept-paritylab-check <digest>`. A maintainer who has read the change comments that line and runs the job
again. The digest is of the changed files' content, so another change needs another yes. GitHub cannot tell a person from an agent
that uses the person's account, so an agent must never post the line. A new floor applies from the next pull request on.

**What it cannot run.** Native sources (the helpers under `runtime/`, the Darling patches) need Apple's simulator SDK or the full
core build. A hosted runner has neither, so the device runs the *release's* build of them. The report starts from every changed
file: one counts as run when the device run opened it in the kit, or when it is compiled into the two Go binaries. Everything
else but tests, documents and tools is listed, and the job "Changed files the device did not run" is red. For those, install a kit built from the pull request on a Linux box and run the same command there:

```sh
python3 canon/valtools/paritylab/gate.py check --app ParityLab.app --device par1 --out /tmp/paritylab-1
```

`ParityLab.app` is in each release's `frostline-sample-paritylab-*.tar.gz`. The command needs no Xcode, no XCTest and no Mac.

## The rules (`gate.py`)

- **A match is equality.** There is no tolerance. A field on which the Mac's own three runs differ is noise and is not compared.
- **The floor** (`floor.json`) is what holds today. A `gated` probe must pass its steps, and every field must equal the Mac's
  except its listed `gaps`. A gap records the wrong value, and another wrong value fails. An old gap does not.
- **Noise is never gated.** The floor is measured from repeated runs of one kit. A probe whose outcome differed between them is
  `ungated` with the reason; a field that differed is listed in `noisy` and not compared. Measure with one run in `--reverse`
  order: a probe that only passes after another one is noise too.
- **Time.** The quickest probes that hold are gated until they add up to the floor's `--budget`. The others are `ungated` with
  "holds, left out for time". `--first PROBE` spends the budget on a probe before the quicker ones: the two typing probes today.
- **A regression counts when it happens twice.** Every probe runs again, in the same order, in a fresh app on the same device,
  and that run must be clean. There is no third. The result then says `PASS ONLY ON THE SECOND RUN` and names the probes. More
  than two regressions at once fail without a second run.
- **An app that had to be relaunched between probes fails**, whatever the values: it had died or lost its home screen.
- **Not compared:** pixels, timing, and the probes under `ungated`.
- Exit 0 is a pass, 1 a regression, 2 "could not run". A run that did not happen is never a pass.

## Change the floor

Fixing a gap: the check prints the gaps that closed; delete them from `floor.json`. For a new kit, move `FL_RELEASE` in the
workflow and measure again, at least twice, with runs from a hosted runner (the job's `paritylab-*` artifact) among them:

```sh
S=canon/valtools/paritylab/steps
python3 canon/valtools/paritylab/run_device.py --app ParityLab.app --device par1 --out RUN1 \
  --steps $S/pilot_v1.json --steps $S/wave2_v1.json --steps $S/wave3_v1.json --steps $S/wave3_p1_v1.json
python3 canon/valtools/paritylab/gate.py floor --run RUN1 --run RUN2 --run RUN3 --label "Frostline 0.2.0"
```

`--leave-out PROBE=WHY` keeps a probe out by hand. Four are left out today: three are unstable, and one stops the app from
rotating for the probes after it. `floor.json` has each reason under `ungated`.

A probe that leaves `gated`, or a longer `gaps` list, is a regression someone accepted: say why in the pull request.

## Files

| File | What it is |
|---|---|
| `gate.py`, `floor.json` | the check and what it holds the device to |
| `run_device.py` | drives `steps/*.json` with `frostline tap`, `look --raw` and the rest |
| `steps/` | the actions and expectations of every probe, the same files the Mac ran |
| `oracle/` | the Mac's recordings, and the scripts that reduce them |
| `manifest.json`, `wave3_manifest.json`, `wave3_p1_manifest.json`, `schema.py` | the probe catalog with its time budgets, and its validator |
| `run_frostline.py`, `adapter.py`, `scorer.py`, `observations.py`, `cli.py` | the strict comparison: pixels (SSIM), the full accessibility tree, motion curves. It drives the XCUITest harness, so it needs test products from a Mac and Apple's XCTest files installed. The pull request check does not use it |

`run_device.py` leaves out a probe with a step it has no counterpart for: system permission prompts, Safari's own controls, and a
relaunch with an environment variable. It reports these as `not_driven`. Add an action by adding a `do_<action>` method; the
harness (`app/ParityLabHarness/ParityLabHarness.swift`) defines what each action means.

New probe: add the screen and its receipt to `app/`, its steps to a file in `steps/`, and its catalog row to a manifest. Pin
every input (`ParityClock`, `ParityPRNG`), use loopback only, and record it on a Mac before it can be gated.
