# ParityLab: Frostline against Apple's Simulator

ParityLab is a small fixture app (`app/`, bundle `dev.frostline.parity.lab`). Each of its screens, a *probe*, exercises one part of
iOS and publishes a receipt: one accessibility element, `parity.<name>.receipt`, whose label is JSON saying what the app saw
(frames, counters, delegate calls, errors). The same steps ran on Apple's Simulator on a Mac, three times. The check runs them
on a Frostline device and compares the values.

## The pull request check

`.github/workflows/paritylab.yml` runs on a GitHub arm64 runner when a pull request touches the runtime, the launcher or Go code:

1. it installs the release kit named in the workflow (the repository's own action, the kit from the actions cache);
2. `canon/ci/action/pr_kit.py` puts the pull request's scripts and Go binaries into that kit;
3. `gate.py check` boots one device, runs the gated probes with `run_device.py` and compares them with `oracle/`.

**What it cannot run.** Native sources (the helpers under `runtime/`, the Darling patches) need Apple's simulator SDK or the full
core build. A hosted runner has neither, so the device runs the *release's* build of them. The device job lists those files, and
a second job, "Native sources not tested here", fails. For those, install a kit built from the pull request on a Linux box and run the same command there:

```sh
python3 canon/valtools/paritylab/gate.py check --app ParityLab.app --device par1 --out /tmp/paritylab-1
```

`ParityLab.app` is in each release's `frostline-sample-paritylab-*.tar.gz`. The command needs no Xcode, no XCTest and no Mac.

## The rules (`gate.py`)

- **A match is equality.** There is no tolerance. A field on which the Mac's own three runs differ is noise and is not compared.
- **The floor** (`floor.json`) is what holds today. A `gated` probe must pass its steps, and every field must equal the Mac's
  except its listed `gaps`. The check fails when that gets worse. An old gap does not fail it.
- **Noise is never gated.** The floor is measured from repeated runs of one kit. A probe whose outcome differed between them is
  `ungated` with the reason; a field that differed is listed in `gaps` and in `noisy`. Measure with one run in `--reverse`
  order: a probe that only passes after another one is noise too.
- **Time.** The quickest probes that hold are gated until they add up to the floor's `--budget`. The others are `ungated` with
  "holds, left out for time". `--first PROBE` spends the budget on a probe before the quicker ones: the two typing probes today.
- **A regression counts when it happens twice.** The probe runs again in a fresh app on the same device. If it passes
  then, the output says `RERUN-PASSED` and names it.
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
