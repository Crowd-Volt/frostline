# CI

Run your app's Maestro flows and XCUITests on every pull request, on a GitHub-hosted arm64 runner. The Frostline
action installs Frostline, runs the tests, records one flow and comments on the pull request with the results.

- [The smallest workflow](#the-smallest-workflow)
- [Build on macOS, test on Linux](#build-on-macos-test-on-linux)
- [React Native: the Mac builds once](#react-native-the-mac-builds-once)
- [Inputs and outputs](#inputs-and-outputs)
- [How long it takes, and caching](#how-long-it-takes-and-caching)
- [A self-hosted runner: always warm](#a-self-hosted-runner-always-warm)
- [Agents in CI](#agents-in-ci)

## The smallest workflow

You already have an arm64 simulator build of your app (`MyApp.app`) and Maestro flows in your repository:

```yaml
# .github/workflows/ios.yml
name: iOS
on: [pull_request]
permissions:
  contents: read
  pull-requests: write        # the results comment
jobs:
  ios:
    runs-on: ubuntu-24.04-arm
    timeout-minutes: 30
    steps:
      - uses: actions/checkout@v5
      - uses: crowd-volt/frostline@alpha-4.38.46     # pin the commit SHA of the release you reviewed
        with:
          app: build/MyApp.app                # an arm64 simulator build
          flows: flows/                       # a Maestro flow file, or a folder run as a suite
```

## Build on macOS, test on Linux

Only Xcode builds iOS apps, so most repositories build on a `macos-26` runner and hand the build to the Linux job.
[ios-tests.yml](../canon/ci/examples/ios-on-linux/ios-tests.yml) is a complete workflow that does this: it builds
with `xcodebuild build-for-testing`, passes the build (encrypted in a public repository), and runs your XCUITests,
your Maestro flows, and a scripted agent drive on Linux. A sample app comes with it to try first.
[Its README](../canon/ci/examples/ios-on-linux/README.md) walks through it.

## React Native: the Mac builds once

From 4.38.47. A React Native or Expo release build carries its JavaScript. Give the action that build as `rn-shell` and your
project as `rn-project`, and it puts the pull request's JavaScript into the build on Linux
([`frostline rn push`](react-native.md#release-builds-without-a-mac)) and tests that app. The
Mac job runs only when native code changes.

```yaml
      - uses: actions/setup-node@v5
        with: { node-version: 22 }
      - run: npm ci
      - uses: crowd-volt/frostline@alpha-4.38.46     # pin the commit SHA of the release you reviewed
        with:
          rn-shell: shell/MyApp.app           # Release, arm64 simulator, from a macOS job
          rn-project: .
          flows: flows/
```

A native change since the build (a native package, its version, a config plugin, `ios/`) stops the job with
`rn push: the project's native code changed since this shell was built (...): build a new shell on a Mac`. The build
records what it fits on its first push: keep the `rn-app` output and pass it as `rn-shell` in later runs. On an arm64
runner the action installs `qemu-user-static` to run React Native's x86-64 Hermes compiler, unless you pass `rn-hermesc`.

For live work against Metro, see [React Native](react-native.md).

## Inputs and outputs

| Input | Default | What it does |
| --- | --- | --- |
| `app`, `flows` | | run the flows against the app; a folder of flows is a suite with JUnit results |
| `rn-shell`, `rn-project` | , `.` | instead of `app`: put the project's JavaScript into this React Native release build and test that |
| `rn-entry-file`, `rn-hermesc` | | the entry the build used; a Hermes compiler for the runner |
| `xctest-products`, `xctest-platform` | | run `frostline test xctest` on the `build-for-testing` products |
| `record-flow` | the folder's first | with a folder of flows, the one to record |
| `devices` | `1` | devices a suite runs on at once |
| `record-seconds` | `30` | record one flow as an MP4; `0` turns it off |
| `comment` | `true` | post (and update) a results comment on the pull request |
| `review` | `false` | pack the recorded flow as a [review bundle](review.md) |
| `cache` | `true` | keep the downloaded kit in the actions cache |
| `import-from` | | your own copy of the iOS simulator runtime, instead of the download |
| `make-room` | `true` | on a GitHub-hosted runner, delete preinstalled SDKs to free disk space |
| `install` | `true` | `false` uses a Frostline already set up on a self-hosted runner |
| `version` | the action's tag | the release to install |

Outputs: `result` (`passed` or `failed`), `recording-url`, `results-url`, `rn-app`. All of them: [action.yml](../action.yml).

## How long it takes, and caching

Every hosted job starts on a new machine, so each one installs Frostline: about 250 MB of kit (from the actions cache
after the first run) and Apple's 8.5 GB runtime (from Apple every time; caching it measured slower than downloading
it). MEASURED 2026-12-16 on a private repository's 2-vCPU, 7.7 GiB `ubuntu-24.04-arm` runner, kit 4.38.41, the sample
app and its 10-step flow on one device:

| | First run (kit not cached) | Second run (kit cached) |
|---|---|---|
| Whole job | 9 min 47 s | 7 min 47 s |
| Make room on the runner's disk | 56 s | 41 s |
| Install (Apple's download and check about 3 min 45 s of it) | 5 min 05 s | 4 min 51 s |
| Tests: the first launch (without the shared cache) and the flow | 3 min 28 s | 2 min 05 s |

The install skips the setup's first launch on a runner (`--no-prewarm`). With it, the install took 3 to 3.5 minutes
longer here, and the shared-cache build it starts cannot finish within the job. While that build runs, the job's first
launch was refused because the box was full. So the first `frostline up` of the job does that one-time work instead
(about 2 minutes here). With kit 4.38.42 the same two runs took 8 min 36 s and 9 min 37 s (Apple's download 3 min 01 s
and 2 min 38 s; tests 2 min 08 s and 3 min 03 s): the actions cache saves the kit's download, and the runner sets the rest. Public repositories get 4-vCPU runners, which should be faster; that has not been measured
yet. To skip the install on every run, use a self-hosted runner.

## A self-hosted runner: always warm

Install Frostline once on an arm64 machine with the [install](install.md#install-on-the-box-everyone), register it as a GitHub
runner for your repository, and set `install: false`:

```yaml
    runs-on: [self-hosted, linux, ARM64]
    steps:
      - uses: actions/checkout@v5
      - uses: crowd-volt/frostline@alpha-4.38.46
        with:
          install: false
          app: build/MyApp.app
          flows: flows/
```

The job then starts at the tests. One 8-vCPU machine runs several jobs' devices at once
([numbers](numbers.md)). Only let trusted pull requests run on a machine you keep: Frostline is not a sandbox.

## Agents in CI

After the action has installed Frostline, the runner has `frostline` and its MCP server. A step can run an agent
script against the app:

```yaml
      - run: |
          frostline up MyApp
          frostline run agent-smoke.js        # the same script an agent sends over MCP
          frostline down --all --wait
```

Containers only? [The container example](../canon/ci/examples/ios-on-linux/container/) runs Frostline in a
privileged Docker container.
