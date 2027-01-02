# Frostline CI examples

- [`ios-on-linux/`](ios-on-linux/): build an iOS app on a hosted macOS runner, run its XCUITests and an agent drive on a
  hosted Linux arm64 runner. Start here.
- Maestro flows on a self-hosted runner, below.
- [`image/azure-image.sh`](image/azure-image.sh): Frostline installed and its shared cache built, as an image in your own
  Azure subscription, so a VM from it runs devices about a minute after it starts ([CI](../../../docs/ci.md#your-own-image-ready-at-boot)).

## Maestro flows on Frostline CI

`maestro-suite.yml` is a GitHub Actions workflow to copy into an app repository (as `.github/workflows/`) to run
the app's Maestro flows per pull request on one ARM Linux runner with up to eight Frostline devices. It is an
example for a neutral app: nothing here runs in this repository's own CI, and every name in it (`MyApp`, `app/`,
`simulator-app`, `/opt/e2e/...`) is a placeholder to replace.

| File | What it is |
| --- | --- |
| `maestro-suite.yml` | the workflow |
| `reset-fixtures.sh` | a template of the helper that goes into the runner **image** and brings the job's disposable fixtures to a known state |

## Trust model

A pull request is untrusted code. A self-hosted runner that runs it can be turned into a foothold for whatever that
runner can reach, so this example runs a pull request only where that is safe, and does not depend on the repository's
secrets for anything.

1. **Same-repository branches only.** The job's `if` is
   `github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name == github.repository`.
   GitHub evaluates it before it assigns a runner, so a fork's pull request never reaches the self-hosted runner.
   The trigger is `pull_request` only: never `pull_request_target` (it runs with the base repository's token and
   secrets) and never `workflow_run` on a fork's run. A fork's change is run by a maintainer who reviews it and pushes
   it to a branch of this repository, not by adding a label to the fork's pull request (a label does not pin the
   commit the fork pushes next).
2. **Ephemeral runner, one job per VM.** Register runners as ephemeral (`config.sh --ephemeral`, or just-in-time
   runner configuration) and destroy the VM after the job. Nothing a job writes is there for the next one. Do not
   reuse a runner for jobs of different trust levels.
3. **Nothing valuable on the runner.** No repository or cloud secrets in the job, no cloud credentials on the VM, and
   a network route only to the disposable fixtures and to what the build needs. The fixtures hold synthetic data
   only, never a copy of a real environment.
4. **No sticky caches shared with untrusted runs.** No `/var/cache/...` dependency or build cache that outlives a job
   on a runner a pull request can reach. If you want a warm cache, prepare it in the image (read-only for the job's
   user) or use `actions/cache` with a key that a pull request cannot write for the default branch. Install
   dependencies with `--ignore-scripts` where you can, or accept that their install hooks run as the job's user.
5. **A clean workspace.** `actions/checkout` with `persist-credentials: false` and `clean: true`: no token stays in
   the workspace's git config for the pull request's own code to read.
6. **Privilege lives in the image, not in the checkout.** The only privileged helper (`reset-fixtures.sh`) is a file
   of the image, owned by root. The runner user may run that one file with `sudo -n` and nothing else. The workflow never runs a script from the workspace with
   elevated rights.
7. **The app build comes from a trusted producer.** The simulator `.app` is downloaded from the latest successful
   `push` run of the producer workflow on the default branch (`gh run list --workflow ... --branch ... --event push
   --status success`), not from "the newest artifact with this name", which any pull request that can upload an
   artifact of that name could replace.
8. **Least privilege tokens.** `permissions: contents: read` and `actions: read` at the workflow level and nothing
   else; pin third-party actions to commit SHAs.

The same rule holds for every self-hosted job in this repository: a job on a self-hosted runner carries the fork
guard in its own `if`.

## Shape of a job

1. Reset the fixtures in the background (`reset-fixtures.sh`, from the image). A fast shape keeps the seeded
   database as a template and creates the job's database from it, flushes the cache and restarts the API units.
   For a remote device context, run the fixtures on the job runner and use `frostline net forward PORT` for each port the app needs.
2. Get the app's simulator build from the producer run, restore the execute bits on its Mach-O files (zip drops
   them) and `frostline app add` it. If the pull request only changes JavaScript, bundle that into the build here with
   the app's own tooling. On a persistent runner that kept the build it added last time (a one-job throwaway VM has
   none, and there an early `up` only answers not found), and only when `frostline app list` shows NAME, the devices
   can already come up on that build while the new one builds: start `frostline --device suite-I up NAME --dev
   --minutes 60` for each I from 1 to N in the background at the top of the job, let them finish, then
   `frostline app add BUILD --name NAME --no-warm` (the warm-up is a launch of its own that waits for the whole box,
   so with the devices up it only waits and gives up).
3. Run `frostline test flow .maestro --app NAME --config FILE --devices N --env-file ... --output OUT --adopt-up`
   (`--adopt-up` only when step 2 started the devices early). The devices (`suite-1` .. `suite-N`, all of the
   runner's own account) come up at once, and each runs flows as soon as its own up is done. With `--adopt-up`, a
   device that is already up and ready is moved to the build `app add` filed last, with `relaunch --app NAME`; one
   that refuses that (it started without the device host) is taken down and brought up again. Without it, such a
   device is busy and its up fails: nothing tells a device this job started apart from one another job of the same
   account is using. The flows run in parallel, the longest first, each on the device that frees first. Flows are chosen
   as Maestro chooses them (`flows:` globs, a glob after `!` leaves flows out, `includeTags`/`excludeTags`); a flow may `runFlow` any file inside the
   suite folder (`../common/login.yaml`), never outside it. `--pin GLOB` runs flows that share fixture state one after
   another on the first healthy device (a pin's retry runs on another; it orders flows the config chooses; a pin that
   matches none of them is refused). The order uses
   `--timings` (a previous run's `summary.json`), else 60 s per flow. A flow that ends for a reason other than a step
   (the device, a timeout) runs once more, on another device when one is healthy, and counts as infra if that try fails too.
   A device whose flows end that way within a minute on their first try, twice in a row, takes no more flows while
   another device is healthy. The exit code is one flow's: 0 all passed, 11 a flow failed at a step, 2 a flow the engine
   refused, else the infra failure's code. Every device whose up was tried goes down at the end, also after a failed up,
   Ctrl-C, SIGTERM (a cancelled job, `docker stop`) or SIGHUP. The devices start one after another, by the box's own
   measure of room rather than a count: each next one starts once the box's CPU pressure (doctor's `psi cpu some`) reads
   under 70% twice in a row, 5 s apart (or under 35% once), and waits otherwise, saying the pressure and when the flows
   left should be done. Once no flow waits for a device, one still waiting is not started (`held` in `summary.json`), so
   `--devices 8` on a 4 vCPU box runs on about 4. A device the box refuses (full, busy) does not fail the suite: the
   others run its flows. One refused for want of room is asked again for up to 5 minutes while flows wait, and joins when
   there is room (`waited_s` in `summary.json`). `summary.json` says how many devices were `asked` for, how many `ran` a flow and which
   were `refused` and why, and the run ends with a warning when fewer ran. Compare times only between runs with the same `ran`.
4. Upload `OUT/junit.xml`, `OUT/summary.json`, `OUT/summary.txt`, `OUT/flows/` (each flow's report and pictures) and
   `OUT/up-suite-N.log` (each device's up progress).

Measure your own suite on your own runner: how long the reset, the app setup and the flows take, how the time splits
over 1 to 8 devices, and what a job costs at your runner's price. Start with one device per vCPU, at most eight per
suite; the box starts a device only while its CPU and memory have room for it
([capacity](../../docs/ALPHA-KNOWN-ISSUES.md#devices-and-sessions)), so a runner with less memory, or a large app,
takes fewer, and the suite waits for room (its summary says how many devices ran and why any were refused). On an 8-vCPU, 32 GB ARM box a 42-flow suite took about 380 s
on 8 devices against about 510 s on 4, green in 7 of 7 runs, with the whole box using at most 11.3 GiB; 8 devices on a
16 GB runner are not measured. Flows that share fixture state run one after another (`--pin`) whatever the device
count. `frostline test flow DIR --dry-run` checks every flow of the suite against the supported subset without a
device. A suite of flows runs on one runner. An XCTest suite can be split over several
([how](../../../docs/ci.md#a-long-xctest-suite-several-devices-several-machines)).

## Runner image

Prepare once, capture, start ephemeral runners from it (on Azure, [`image/azure-image.sh`](image/azure-image.sh) `bake --from`
captures a VM you prepared):
- the Frostline kit installed with its installer, and `frostline wait --for cache-ready` done;
- the runner account as the box's only user (its devices share the box's memory; extra team members each take a share);
- the fixtures' stack (for example a docker compose project bound to localhost, with mock third-party services),
  seeded once into a template, plus the flow environment template with synthetic personas;
- `reset-fixtures.sh` at its fixed path, root-owned;
- your app's toolchain (a language runtime and a dependency cache that the job's user cannot write).

## Gaps to know about

- At most eight devices per suite; the box admits devices by its measured CPU and memory ([numbers](../../../docs/numbers.md)).
- A flow over its `--deadline` (default 240 s) ends with `timeout` and runs once more, then counts as infra; long flows on
  a loaded runner may need more.
