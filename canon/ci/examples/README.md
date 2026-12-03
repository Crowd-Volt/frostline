# Frostline CI examples

- [`ios-on-linux/`](ios-on-linux/): build an iOS app on a hosted macOS runner, run its XCUITests and an agent drive on a
  hosted Linux arm64 runner. Start here.
- Maestro flows on a self-hosted runner, below.

## Maestro flows on Frostline CI

`maestro-suite.yml` is a GitHub Actions workflow to copy into an app repository (as `.github/workflows/`) to run
the app's Maestro flows per pull request on one ARM Linux runner with up to four Frostline devices. It is an
example for a neutral app: nothing here runs in this repository's own CI, and every name in it (`MyApp`, `app/`,
`simulator-app`, `/opt/e2e/...`) is a placeholder to replace.

| File | What it is |
| --- | --- |
| `maestro-suite.yml` | the workflow |
| `reset-fixtures.sh` | a template of the helper that goes into the runner **image** and brings the job's disposable fixtures to a known state |
| `stage-maestro-suite.py` | for kits before 4.37.17 only: flattens a nested Maestro folder tree into one level (newer kits read the tree and its `config.yaml` themselves) |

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
   of the image, owned by root. The runner user may run that one file with `sudo -n` (and `sudo -n -u fl-shard-N`
   for the shard accounts below) and nothing else. The workflow never runs a script from the workspace with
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
   the app's own tooling.
3. Run `frostline test flow .maestro --config FILE --devices N --env-file ...`. Flows are chosen as Maestro chooses them
   (`flows:` globs, `includeTags`/`excludeTags`); nested flows keep their relative `runFlow` paths; `--pin GLOB=I` keeps
   flows that share fixture state on one shard. The split uses `--timings` (a previous run's `summary.json`, failed
   flows included), else the runner's own history, else counts.
4. Upload `junit.xml`, `summary.json`, `summary.txt` and the shard folders as artifacts.

Measure your own suite on your own runner: how long the reset, the app setup and the flows take, how the time splits
over 1 to 4 devices, and what a job costs at your runner's price. Frostline supports four local devices per machine
and each device takes about two vCPUs; for more parallelism use a matrix of runners with `--shards K --shard-index I
--devices N` (the suite splits over K x N slots, runner I runs its N on its own devices) and the same timings file.

## Runner image

Prepare once, capture, start ephemeral runners from it:
- the Frostline kit installed with its installer, and `frostline wait --for cache-ready` done;
- `fl-shard-1` .. `fl-shard-4` added as team members (`sudo useradd -m -s /bin/bash fl-shard-N` and
  `sudo frostline team add fl-shard-N`), and the runner account allowed `sudo -n -u fl-shard-N`;
- the fixtures' stack (for example a docker compose project bound to localhost, with mock third-party services),
  seeded once into a template, plus the flow environment template with synthetic personas;
- `reset-fixtures.sh` at its fixed path, root-owned;
- your app's toolchain (a language runtime and a dependency cache that the job's user cannot write).

## Gaps to know about

- At most four local devices per machine.
- `FROSTLINE_CHILD_ENV_*` switches set for the job reach the shard accounts (short switch values only; a path is refused).
- A flow over its `--deadline` (default 240 s) is a failed flow (`timeout`); long flows on a loaded runner may need more.
